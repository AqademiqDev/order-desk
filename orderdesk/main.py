"""The web app: four screens (Orders, Gemini, Listen, Library) over the desk.

Runs on the producer's laptop and opens in the browser. Localhost only. There is no login:
you pick your name, and every decision is logged with it.
"""

from __future__ import annotations

import json
import mimetypes
from contextlib import asynccontextmanager
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, Form, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import conform as cf
from . import bridge as br
from . import catalogue as cat
from . import checks as ck
from . import packaging as pk
from . import runner as rn
from . import sheets as sh
from . import sources as src
from .sourcing import library_index
from . import changes, guide, intake, ledger, prompts
from .desk import Desk, DeskError
from .settings import Settings
from .settings import load as load_settings

# Windows does not always know these; the fonts in static/fonts need them.
mimetypes.add_type("font/woff2", ".woff2")
mimetypes.add_type("image/svg+xml", ".svg")

HERE = Path(__file__).parent


def static_stamp() -> str:
    """The newest change time of the files in static/, as a short stamp."""
    newest = max((f.stat().st_mtime_ns for f in (HERE / "static").rglob("*") if f.is_file()), default=0)
    return format(newest // 1_000_000, "x")


COOKIE = "od_person"
# The order's own screens, which show its path at the top.
PATH_PAGES = {"gemini.html": "gemini", "sources.html": "sources",
              "engine_check.html": "check", "check.html": "check",
              "package_form.html": "package", "package.html": "package"}


def create_app(settings: Settings | None = None, desk: Desk | None = None,
               start_workers: bool = True) -> FastAPI:
    settings = settings or load_settings()
    desk = desk or Desk(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if start_workers:
            desk.start_workers()
        yield
        if start_workers:
            desk.stop_workers()

    app = FastAPI(title="Order Desk", lifespan=lifespan)
    app.state.desk = desk
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.globals["roles"] = intake.ROLES
    # A stamp on /static links, so a browser never runs an old od.js after an update.
    templates.env.globals["v"] = static_stamp()
    templates.env.globals["old_names"] = {
        role: ", ".join(k for k, v in intake.OLD_ROLE_NAMES.items() if v == role)
        for role in intake.ROLES
    }

    def who(request: Request):
        return desk.person(request.cookies.get(COOKIE))

    def page(request: Request, name: str, **ctx) -> HTMLResponse:
        ctx.setdefault("person", who(request))
        ctx.setdefault("open_tickets", len(desk.open_tickets()) + len(factory_tickets()))
        ctx.setdefault("simulated", getattr(desk.generator, "simulated", False))
        ctx.setdefault("generator_label", desk.generator_label)
        if name in PATH_PAGES and isinstance(ctx.get("o"), dict) and "steps" not in ctx:
            ctx["steps"] = guide.path(guide.facts(desk, ctx["o"]["id"]))[0]
        return templates.TemplateResponse(request, name, ctx)

    def need_person(request: Request):
        p = who(request)
        if p is None:
            return None, RedirectResponse("/?next=" + quote(str(request.url.path)), 303)
        return p, None

    # ----- people -----

    @app.get("/", response_class=HTMLResponse)
    def home(request: Request, next: str = "/orders"):
        if who(request):
            return RedirectResponse(next, 303)
        return page(request, "person.html", people=settings.people, next=next)

    @app.post("/person")
    def set_person(name: str = Form(...), next: str = Form("/orders")):
        if desk.person(name) is None:
            return RedirectResponse("/", 303)
        r = RedirectResponse(next if next.startswith("/") else "/orders", 303)
        r.set_cookie(COOKIE, name, httponly=True, samesite="strict")
        return r

    @app.post("/person/clear")
    def clear_person():
        r = RedirectResponse("/", 303)
        r.delete_cookie(COOKIE)
        return r

    # ----- orders -----

    @app.get("/orders", response_class=HTMLResponse)
    def orders(request: Request):
        p, redirect = need_person(request)
        if redirect:
            return redirect
        board = desk.board()
        for o in board:
            o["next"] = guide.path(guide.facts(desk, o["id"]))[1]
            o["lane"] = desk.runner.summary(o["id"])
        return page(request, "orders.html", board=board, jobs=desk.jobs(),
                    failed=desk.failed_jobs(), runner=_runner_state(desk))

    @app.get("/orders/new", response_class=HTMLResponse)
    def new_order(request: Request):
        p, redirect = need_person(request)
        if redirect:
            return redirect
        return page(request, "order_new.html", form={}, result=None,
                    defaults=intake.DEFAULT_TARGET_LUFS, **_sheet_ctx(desk))

    @app.post("/orders/new", response_class=HTMLResponse)
    async def create_order(request: Request):
        p, redirect = need_person(request)
        if redirect:
            return redirect
        form = dict(await request.form())
        order = _order_from_form(form)
        oid, result = desk.create_order(p, order)
        if oid is None:
            return page(request, "order_new.html", form=form, result=result,
                        defaults=intake.DEFAULT_TARGET_LUFS, **_sheet_ctx(desk))
        return RedirectResponse(f"/orders/{oid}", 303)

    # ----- spec sheets (step 3, stop 2) -----

    @app.post("/sheets", response_class=HTMLResponse)
    async def sheet_upload(request: Request):
        p, redirect = need_person(request)
        if redirect:
            return redirect
        form = await request.form()
        up = form.get("sheet")
        try:
            if up is None or not hasattr(up, "read"):
                raise sh.SheetError("Choose the sheet's file first.")
            data = await up.read()
            sid = desk.runner.sheets.add(p, up.filename or "", data)
        except sh.SheetError as e:
            return page(request, "order_new.html", form={}, result=None,
                        defaults=intake.DEFAULT_TARGET_LUFS, sheet_error=str(e),
                        **_sheet_ctx(desk))
        return RedirectResponse(f"/sheets/{sid}", 303)

    def sheet_page(request: Request, sid: int, form: dict | None = None, errors=None,
                   result=None) -> HTMLResponse:
        reader = desk.runner.sheets
        s = reader.get(sid)
        draft = reader.draft(s) if s["status"] == "read" else None
        prov = draft.prov if draft else {}
        if form is None:
            form = dict(draft.form) if draft else {}
        check = intake.check(_order_from_form(form)) if draft else None
        return page(request, "sheet.html", sh=s, calls=reader.calls(sid), draft=draft,
                    prov=prov, form=form, check=check, errors=errors or [], result=result,
                    defaults=intake.DEFAULT_TARGET_LUFS, read_again=sh.READ_AGAIN,
                    **_sheet_ctx(desk))

    @app.get("/sheets/{sid}", response_class=HTMLResponse)
    def sheet_view(request: Request, sid: int):
        p, redirect = need_person(request)
        if redirect:
            return redirect
        return sheet_page(request, sid)

    @app.post("/sheets/{sid}/start", response_class=HTMLResponse)
    async def sheet_start(request: Request, sid: int):
        p, redirect = need_person(request)
        if redirect:
            return redirect
        form = dict(await request.form())
        oid, result, errors = desk.runner.sheets.start(p, sid, _order_from_form(form), form)
        if oid is None:
            return sheet_page(request, sid, form=form, errors=errors, result=result)
        return RedirectResponse(f"/orders/{oid}", 303)

    @app.post("/sheets/{sid}/again")
    def sheet_again(request: Request, sid: int):
        p, redirect = need_person(request)
        if redirect:
            return redirect
        try:
            desk.runner.sheets.read_again(p, sid)
        except sh.SheetError as e:
            return sheet_page(request, sid, errors=[str(e)])
        return RedirectResponse(f"/sheets/{sid}", 303)

    @app.get("/orders/{oid}", response_class=HTMLResponse)
    def order_detail(request: Request, oid: int, note: str = ""):
        p, redirect = need_person(request)
        if redirect:
            return redirect
        o = desk.order(oid)
        o["pocket"] = json.loads(o["pocket_json"]) if o.get("pocket_json") else None
        o["factory_lengths"] = json.loads(o.get("factory_lengths_json") or "[]")
        cards = desk.cards(oid)
        catalogue_items = catalogue_list()
        for c in cards:
            c["not_in_catalogue"] = (cat.unknown(c["instruments"], catalogue_items)
                                     if catalogue_items else [])
        accepted = desk.accepted_loops(oid)
        for c in cards:
            c["seconds"] = c["length_samples"] / intake.SAMPLE_RATE
            c["gemini_slots"] = intake.gemini_slots(c["pool_size"])
            c["accepted"] = sum(1 for lp in accepted if lp["role"] == c["role"])
        mono, stereo = intake.decoded_mb([intake.CardOut(c["role"], c["length_value"],
                                                         c["length_samples"], c["pool_size"],
                                                         c["target_lufs"], "", "")
                                          for c in cards])
        takes = [dict(r) for r in desk.db.all(
            "SELECT t.*, b.model FROM takes t JOIN batches b ON b.id=t.batch_id"
            " WHERE t.order_id=? ORDER BY t.id", oid)]
        batches = [dict(r) for r in desk.db.all(
            "SELECT * FROM batches WHERE order_id=? ORDER BY id", oid)]
        events = [dict(r) for r in desk.db.all(
            "SELECT * FROM events WHERE order_id=? ORDER BY id DESC LIMIT 30", oid)]
        steps, next_step = guide.path(guide.facts(desk, oid))
        return page(request, "order.html", o=o, cards=cards, warnings=desk.order_warnings(oid),
                    steps=steps, next_step=next_step,
                    tickets=desk.open_tickets(oid), takes=takes, batches=batches,
                    accepted=accepted, spent=desk.spent_order(oid), mono_mb=mono,
                    stereo_mb=stereo, events=events, note=note,
                    sheet=desk.runner.sheets.for_order(oid), **_lane(desk, oid))

    # ----- Gemini -----

    @app.get("/orders/{oid}/gemini", response_class=HTMLResponse)
    def gemini(request: Request, oid: int, note: str = ""):
        p, redirect = need_person(request)
        if redirect:
            return redirect
        prompt = desk.draft_prompt(oid)
        if note.strip():
            prompt = prompt + " " + note.strip()
        return page(request, "gemini.html", o=desk.order(oid), prompt=prompt,
                    model="lyria-3-pro-preview", n=min(2, settings.max_takes_per_request), errors=[],
                    bare=prompts.layers_without_instruments(desk.cards(oid)),
                    **_spend(desk, settings, oid))

    @app.post("/orders/{oid}/gemini", response_class=HTMLResponse)
    def gemini_send(request: Request, oid: int, prompt: str = Form(...),
                    model: str = Form(...), n: int = Form(...)):
        p, redirect = need_person(request)
        if redirect:
            return redirect
        try:
            desk.request_takes(p, oid, model, n, prompt)
        except DeskError as e:
            return page(request, "gemini.html", o=desk.order(oid), prompt=prompt, model=model,
                        n=n, errors=[str(e)], bare=[], **_spend(desk, settings, oid))
        return RedirectResponse(f"/orders/{oid}", 303)

    # ----- the factory lane (the runner, step 3) -----

    def back(oid: int, note: str = "") -> RedirectResponse:
        return RedirectResponse(f"/orders/{oid}" + (f"?note={quote(note)}" if note else "")
                                + "#factory", 303)

    @app.post("/orders/{oid}/factory/start")
    def factory_start(request: Request, oid: int, project: str = Form("")):
        p, redirect = need_person(request)
        if redirect:
            return redirect
        try:
            desk.runner.start_lane(p, oid, project)
        except rn.RunnerError as e:
            return back(oid, str(e))
        return back(oid)

    @app.post("/runner/stages/{sid}/brief")
    def factory_brief(request: Request, sid: int):
        p, redirect = need_person(request)
        if redirect:
            return redirect
        oid = desk.runner.stage(sid)["order_id"]
        try:
            desk.runner.brief_in_place(p, sid)
        except rn.RunnerError as e:
            return back(oid, str(e))
        return back(oid)

    @app.post("/runner/stages/{sid}/make")
    async def factory_make(request: Request, sid: int):
        p, redirect = need_person(request)
        if redirect:
            return redirect
        oid = desk.runner.stage(sid)["order_id"]
        form = await request.form()
        try:
            desk.runner.make_overnight(p, sid, [str(x) for x in form.getlist("stem")])
        except rn.RunnerError as e:
            return back(oid, str(e))
        return back(oid)

    @app.post("/runner/stages/{sid}/retry")
    def factory_retry(request: Request, sid: int, how: str = Form(...)):
        p, redirect = need_person(request)
        if redirect:
            return redirect
        try:
            desk.runner.retry(p, sid, how)
        except rn.RunnerError as e:
            return RedirectResponse(f"/runner/stages/{sid}?note={quote(str(e))}", 303)
        return RedirectResponse(f"/runner/stages/{sid}", 303)

    @app.get("/runner/stages/{sid}", response_class=HTMLResponse)
    def runner_stage(request: Request, sid: int, note: str = ""):
        p, redirect = need_person(request)
        if redirect:
            return redirect
        try:
            st = desk.runner.stage(sid)
        except rn.RunnerError:
            return Response("No such stage.", status_code=404)
        return page(request, "runner_stage.html", st=st, o=desk.order(st["order_id"]),
                    calls=desk.runner.calls(sid), lane=desk.runner.lane(st["order_id"]),
                    retryable=st["kind"] in rn.RUNNER_KINDS and st["status"] in rn.RETRYABLE,
                    note=note)

    @app.post("/runner/pause")
    def runner_pause(request: Request, paused: int = Form(...), next: str = Form("/orders")):
        p, redirect = need_person(request)
        if redirect:
            return redirect
        desk.runner.set_paused(p, bool(paused))
        return RedirectResponse(next if next.startswith("/") else "/orders", 303)

    # ----- Listen -----

    factory = br.Bridge(settings.listening_tickets_dir, settings.listening_answers_dir)

    def factory_tickets() -> list:
        """The producer's listening tickets, found by a scan each time a page or the status
        poll (every 2.5 s) asks."""
        try:
            return factory.open_tickets()
        except OSError:
            return []

    @app.get("/listen", response_class=HTMLResponse)
    def listen(request: Request):
        p, redirect = need_person(request)
        if redirect:
            return redirect
        return page(request, "listen.html", tickets=desk.open_tickets(), jobs=desk.jobs(),
                    factory=factory_tickets(), factory_answered=factory.answered_tickets(),
                    factory_down=settings.listening_configured and not factory.reachable(),
                    factory_dir=str(settings.listening_tickets_dir))

    @app.get("/listen/factory/{ftid}", response_class=HTMLResponse)
    def factory_ticket(request: Request, ftid: str, error: str = ""):
        p, redirect = need_person(request)
        if redirect:
            return redirect
        try:
            t = factory.load(ftid, check_audio=True)
        except br.BridgeError:
            return RedirectResponse("/listen", 303)
        record = factory.read_answers(ftid)
        return page(request, "ticket_factory.html", t=t, error=error,
                    answered=factory.answered(ftid), record=record,
                    unheard=br.unheard(record, t.data) if record else [],
                    types=br.QUESTION_TYPES,
                    tags=br.CHANGE_TAGS, parse_time=br.parse_time,
                    listen_mark=br.listen_mark)

    @app.post("/listen/factory/{ftid}")
    async def factory_submit(request: Request, ftid: str):
        p, redirect = need_person(request)
        if redirect:
            return redirect
        form = await request.form()
        try:
            t = factory.load(ftid, check_audio=False)
            answers: dict[str, dict] = {}
            for q in t.questions():
                qid, qtype = q.get("id"), q.get("type")
                choice = form.get(f"a_{qid}") or ""
                if qtype == "pick_any" and choice != "change":
                    value = form.getlist(f"pick_{qid}")
                elif qtype == "note":
                    value = form.get(f"text_{qid}", "")
                else:
                    value = choice or None
                a = {"answer": value, "note": form.get(f"note_{qid}", ""),
                     "heard": _heard(form.get(f"heard_{qid}"))}
                if value == "change":
                    a["change"] = {
                        "tags": form.getlist(f"tags_{qid}"),
                        "text": form.get(f"change_{qid}", ""),
                        "time_marks": [m for m in (form.get(f"marks_{qid}") or "")
                                       .replace(";", ",").split(",") if m.strip()]}
                answers[qid] = a
            path = factory.answer(ftid, form.get("ticket_sha256", ""), p.name, p.role,
                                  answers, device=form.get("device", ""))
            desk.db.event(p.name, "listening ticket answered", None, ticket=ftid,
                          answers_file=str(path))
        except br.BridgeError as e:
            return RedirectResponse(f"/listen/factory/{ftid}?error=" + quote(str(e)), 303)
        return RedirectResponse(f"/listen/factory/{ftid}", 303)  # the answers as written

    def _heard(raw) -> list:
        """The files the page says were really played, as a list of paths."""
        try:
            v = json.loads(raw or "[]")
        except ValueError:
            raise br.BridgeError("The page's record of what was played can't be read.")
        return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []

    @app.get("/audio/factory/{ftid}")
    def factory_audio(ftid: str, f: str):
        """The ticket's WAV byte for byte: no re-encode, no gain."""
        try:
            path = factory.audio_file(ftid, f)
        except br.BridgeError as e:
            return Response(str(e), status_code=409)
        return FileResponse(path, media_type="audio/wav")

    @app.get("/listen/{tid}", response_class=HTMLResponse)
    def ticket(request: Request, tid: int, error: str = ""):
        p, redirect = need_person(request)
        if redirect:
            return redirect
        try:
            t = desk.ticket(tid)
        except DeskError:
            return RedirectResponse("/listen", 303)
        o = desk.order(t["order_id"])
        ctx = {"t": t, "o": o, "error": error, "cards": desk.cards(o["id"])}
        if t["kind"] == "take_audition":
            ctx["batch"] = dict(desk.db.one("SELECT * FROM batches WHERE id=?", t["ref_id"]))
            ctx["takes"] = [dict(r) for r in desk.db.all(
                "SELECT * FROM takes WHERE batch_id=? ORDER BY id", t["ref_id"])]
            ctx["tags"] = changes.ALL_TAGS
        elif t["kind"] == "source_audition":
            ctx["sounds"] = [s for s in desk.sourcing.for_order(o["id"])
                             if s["status"] == "shortlisted"]
            ctx["reasons"] = desk.sourcing.rejected_reasons(o["id"])
        elif t["kind"] == "check_mix":
            ctx["check"] = desk.checks.get(t["ref_id"])
            ctx["mix_names"] = ck.MIXES
        elif t["kind"] == "stem_pick":
            splits = [dict(r) for r in desk.db.all(
                "SELECT * FROM splits WHERE take_id=? ORDER BY id", t["ref_id"])]
            ctx["visible"] = [s for s in splits if not s["hidden"]]
            ctx["hidden"] = [s for s in splits if s["hidden"]]
            ctx["quiet_dbfs"] = f"{cf.NEAR_SILENT_DBFS:g}"
        else:
            loops = [lp for lp in desk.loops_for_take(t["ref_id"])
                     if lp["status"] in ("review", "failed", "changed")]
            for lp in loops:
                lp["role_flags"] = desk.role_flags(lp) if lp["status"] == "review" else []
                if lp["length_samples"]:
                    lp["seconds"] = lp["length_samples"] / intake.SAMPLE_RATE
                lp["a"] = (desk.loop(lp["parent_id"]) if lp.get("parent_id") else None)
                lp["change"] = json.loads(lp["change_json"]) if lp.get("change_json") else None
            # Show what is waiting for a decision; a changed version shows as A beside its B.
            shown_as_a = {lp["a"]["id"] for lp in loops if lp["a"]}
            ctx["loops"] = [lp for lp in loops if lp["status"] != "changed"]
            ctx["tags"] = changes.ALL_TAGS
            ctx["max_rounds"] = changes.MAX_ROUNDS
            ctx["waiting"] = [lp for lp in loops if lp["status"] == "changed"
                              and lp["id"] not in shown_as_a]
        return page(request, f"ticket_{t['kind']}.html", **ctx)

    def _change_from(form, key: str) -> dict:
        time_raw = (form.get(f"time_{key}") or "").strip()
        try:
            time_s = float(time_raw) if time_raw else None
        except ValueError:
            raise DeskError("Give the time mark in seconds, for example 7.5.") from None
        return {"tags": form.getlist(f"tags_{key}"), "text": form.get(f"text_{key}", ""),
                "time_s": time_s}

    def _loop_decisions(form) -> dict:
        out = {}
        for k, v in form.items():
            if not k.startswith("loop_"):
                continue
            lid = int(k[5:])
            out[lid] = ({"change": _change_from(form, str(lid))} if v == "change"
                        else {"accept": "keep", "keep": "keep", "keep_a": "keep_a",
                              "reject": "toss", "toss": "toss"}.get(v, "toss"))
        return out

    @app.post("/listen/{tid}")
    async def ticket_submit(request: Request, tid: int):
        p, redirect = need_person(request)
        if redirect:
            return redirect
        form = await request.form()
        try:
            t = desk.ticket(tid)
            if t["kind"] == "take_audition":
                keep = {}
                for k, v in form.items():
                    if not k.startswith("take_"):
                        continue
                    i = int(k[5:])
                    keep[i] = ({"change": _change_from(form, f"t{i}")} if v == "change"
                               else {"keep": "split", "whole": "whole"}.get(v, "toss"))
                desk.decide_takes(p, tid, keep)
                notes = [json.loads(r["change_json"])["note"] for r in desk.db.all(
                    "SELECT change_json FROM takes WHERE batch_id=? AND status='change'",
                    t["ref_id"])]
                if notes:
                    # Changes to the music itself: new takes, with the cost shown first.
                    return RedirectResponse(f"/orders/{t['order_id']}/gemini?note="
                                            + quote(" ".join(n for n in notes if n)), 303)
            elif t["kind"] == "source_audition":
                decisions = {int(k[6:]): (v, form.get(f"reason_{k[6:]}", ""))
                             for k, v in form.items() if k.startswith("sound_")}
                desk.sourcing.decide(p, tid, decisions, form.get("none_reason", ""))
                return RedirectResponse(f"/orders/{t['order_id']}/sources", 303)
            elif t["kind"] == "check_mix":
                desk.checks.decide(p, tid, {n: (form.get(f"verdict_{n}", ""),
                                                form.get(f"note_{n}", "")) for n in ck.MIXES})
                return RedirectResponse(f"/checks/{t['ref_id']}", 303)
            elif t["kind"] == "stem_pick":
                ids = [int(k[6:]) for k in form.keys() if k.startswith("split_")]
                picks = {i: ((form.get(f"role_{i}") or "") if form.get(f"use_{i}") else None)
                         for i in ids}
                desk.pick_stems(p, tid, picks)
            else:
                decisions = _loop_decisions(form)
                asked = {lid: d["change"] for lid, d in decisions.items() if isinstance(d, dict)}
                if asked and not form.get("confirmed"):
                    # Show in plain words what will change, before anything runs.
                    plans = {lid: desk.change_plan(lid, ch["tags"], ch["text"], ch["time_s"])
                             for lid, ch in asked.items()}
                    loops = {lid: desk.loop(lid) for lid in plans}
                    return page(request, "ticket_confirm.html", t=t, o=desk.order(t["order_id"]),
                                plans=plans, loops=loops, form=list(form.multi_items()))
                desk.review_loops(p, tid, decisions)
                notes = []
                for ch in asked.values():
                    music = [x for x in ch["tags"] if x in changes.MUSIC_TAGS]
                    if music:
                        notes.append(changes.music_note(music, ch["text"]))
                if notes:
                    return RedirectResponse(f"/orders/{t['order_id']}/gemini?note="
                                            + quote(" ".join(notes)), 303)
        except (DeskError, src.SourceError, ck.CheckError) as e:
            return RedirectResponse(f"/listen/{tid}?error=" + quote(str(e)), 303)
        return RedirectResponse("/listen", 303)

    # ----- Recorded sounds (step 2, stop 3) -----

    def catalogue_list() -> list:
        if not settings.factory_workshop_dir or not Path(settings.factory_workshop_dir).is_dir():
            return []
        return cat.read(settings.factory_workshop_dir)

    @app.get("/orders/{oid}/sources", response_class=HTMLResponse)
    def sources_page(request: Request, oid: int, q: str = "", error: str = "", made: str = ""):
        p, redirect = need_person(request)
        if redirect:
            return redirect
        sounds = desk.sourcing.for_order(oid)
        sets = sorted({s["set_name"] for s in sounds})
        return page(request, "sources.html", o=desk.order(oid), sounds=sounds, sets=sets,
                    ticked_sets=sorted({s["set_name"] for s in sounds if s["status"] == "ticked"}),
                    shortlisted=[s for s in sounds if s["status"] == "shortlisted"],
                    bundles=desk.sourcing.bundles(oid), q=q, error=error, made=made,
                    library=library_index(settings.libraries, q) if q else [],
                    libraries=settings.libraries, licences=src.ALLOWED_LICENCES,
                    refused=list(src.REFUSED_LICENCES), reasons=desk.sourcing.rejected_reasons(oid))

    @app.post("/orders/{oid}/sources/add")
    async def sources_add(request: Request, oid: int):
        p, redirect = need_person(request)
        if redirect:
            return redirect
        form = await request.form()
        try:
            origin = form.get("origin", "file")
            lib_file = None
            licence = form.get("licence", "")
            fields = {"title": form.get("title", ""), "creator": form.get("creator", ""),
                      "url": form.get("url", ""), "terms_quote": form.get("terms_quote", "")}
            lic_page = None
            up_lic = form.get("licence_page")
            if up_lic is not None and getattr(up_lic, "filename", ""):
                lic_page = (up_lic.filename, await up_lic.read())
            if origin == "library":
                lib = next((x for x in settings.libraries if x["name"] == form.get("library")),
                           None)
                if lib is None:
                    raise src.SourceError("No such library.")
                lib_file = (Path(lib["path"]) / form.get("rel", "")).resolve()
                if Path(lib["path"]).resolve() not in lib_file.parents or not lib_file.is_file():
                    raise src.SourceError("That file isn't in the library.")
                licence = lib["licence"]
                fields = {"title": form.get("title") or f"{lib_file.stem}, {lib.get('title', lib['name'])}",
                          "creator": lib.get("creator", ""), "url": lib.get("url", ""),
                          "terms_quote": lib.get("terms_quote", "")}
                if lib.get("terms_page"):
                    tp = Path(lib["terms_page"])
                    lic_page = (tp.name, tp.read_bytes())
            s = src.SourceIn(set_name=form.get("set_name", "").strip(), origin=origin,
                             licence=licence, **fields)
            data, name = None, ""
            up = form.get("file")
            if lib_file is None:
                if up is None or not getattr(up, "filename", ""):
                    raise src.SourceError("Choose the sound file you downloaded.")
                data, name = await up.read(), up.filename
            desk.sourcing.add(p, oid, s, data=data, original_name=name, library_file=lib_file,
                              licence_page=lic_page)
        except src.SourceError as e:
            return RedirectResponse(f"/orders/{oid}/sources?error=" + quote(str(e)), 303)
        return RedirectResponse(f"/orders/{oid}/sources", 303)

    @app.post("/orders/{oid}/sources/listen")
    def sources_listen(request: Request, oid: int):
        p, redirect = need_person(request)
        if redirect:
            return redirect
        try:
            tid = desk.sourcing.ask_listen(p, oid)
        except src.SourceError as e:
            return RedirectResponse(f"/orders/{oid}/sources?error=" + quote(str(e)), 303)
        return RedirectResponse(f"/listen/{tid}", 303)

    @app.post("/orders/{oid}/sources/bundle")
    def sources_bundle(request: Request, oid: int, set_name: str = Form(...)):
        p, redirect = need_person(request)
        if redirect:
            return redirect
        try:
            out = desk.sourcing.bundle(p, oid, set_name)
        except src.SourceError as e:
            return RedirectResponse(f"/orders/{oid}/sources?error=" + quote(str(e)), 303)
        return RedirectResponse(f"/orders/{oid}/sources?made=" + quote(out["command"]), 303)

    @app.get("/audio/source/{sid}")
    def audio_source(request: Request, sid: int):
        row = desk.db.one("SELECT * FROM sources WHERE id=?", sid)
        if row is None:
            return Response(status_code=404)
        path = desk.abs(row["path"])
        if not path.exists() or src.sha256_file(path) != row["sha256"]:
            return Response("This file changed or was moved; not played.", status_code=409)
        if path.suffix.lower() in (".wav", ".flac"):
            return FileResponse(path, media_type="audio/wav" if path.suffix.lower() == ".wav"
                                else "audio/flac")
        # Browsers don't play AIFF: decode it to WAV, losslessly, for listening only.
        x, sr = cf.load(path)
        return _wav(request, cf.to_wav_bytes(x, sr))

    # ----- Engine checks (step 2, stop 4) -----

    @app.get("/orders/{oid}/engine-check", response_class=HTMLResponse)
    def engine_check_page(request: Request, oid: int, zone: str = "", error: str = ""):
        p, redirect = need_person(request)
        if redirect:
            return redirect
        form = None
        zone_dir = Path(zone) if zone else None
        if zone_dir is not None:
            if zone_dir.is_dir():
                form = desk.checks.form(oid, zone_dir)
            elif not error:
                error = f"{zone} is not a folder."
        return page(request, "engine_check.html", o=desk.order(oid), zones=desk.checks.zones(),
                    zone=zone, form=form, error=error, checks=desk.checks.for_order(oid),
                    missing=desk.checks.engine_missing(), engine_dir=str(settings.engine_dir),
                    deliveries=str(settings.factory_deliveries_dir or ""))

    @app.post("/orders/{oid}/engine-check")
    async def engine_check_ask(request: Request, oid: int):
        p, redirect = need_person(request)
        if redirect:
            return redirect
        form = await request.form()
        zone = form.get("zone", "")
        roles = {form[k]: (form.get("role_" + k[6:]) or None)
                 for k in form.keys() if k.startswith("fname_")}
        gemini = {int(k[5:]): True for k in form.keys() if k.startswith("loop_")}
        try:
            cid = desk.checks.ask(p, oid, Path(zone), roles, gemini)
        except (ck.CheckError, DeskError) as e:
            return RedirectResponse(f"/orders/{oid}/engine-check?zone={quote(zone)}&error="
                                    + quote(str(e)), 303)
        return RedirectResponse(f"/checks/{cid}", 303)

    @app.get("/checks/{cid}", response_class=HTMLResponse)
    def check_page(request: Request, cid: int):
        p, redirect = need_person(request)
        if redirect:
            return redirect
        try:
            c = desk.checks.get(cid)
        except ck.CheckError:
            return RedirectResponse("/orders", 303)
        t = desk.db.one("SELECT id FROM tickets WHERE kind='check_mix' AND ref_id=? AND"
                        " status='open'", cid)
        return page(request, "check.html", c=c, o=desk.order(c["order_id"]), mix_names=ck.MIXES,
                    open_ticket=t["id"] if t else None, fail_help=ck.fail_help(c),
                    job=next((j for j in desk.jobs() if j["kind"] == "engine_check" and
                              json.loads(j["payload_json"]).get("check_id") == cid), None))

    @app.get("/audio/check/{cid}/{name}")
    def audio_check(cid: int, name: str):
        try:
            path = desk.checks.mix_file(cid, name)
        except ck.CheckError:
            path = None
        if path is None or not path.exists():
            return Response(status_code=404)
        return FileResponse(path, media_type="audio/wav")

    # ----- The package (step 2, stop 5) -----

    @app.get("/orders/{oid}/package", response_class=HTMLResponse)
    def package_page(request: Request, oid: int, delivery: str = "", error: str = ""):
        p, redirect = need_person(request)
        if redirect:
            return redirect
        zones = None
        if delivery:
            try:
                zones = desk.packages.zones(oid, Path(delivery))
            except pk.PackageError as e:
                error = error or str(e)
        return page(request, "package_form.html", o=desk.order(oid),
                    deliveries=desk.packages.deliveries(), delivery=delivery, zones=zones,
                    error=error, packages=desk.packages.for_order(oid),
                    deliveries_dir=str(settings.factory_deliveries_dir or ""),
                    delivery_label=lambda d: pk.delivery_label(d, settings.factory_deliveries_dir))

    @app.post("/orders/{oid}/package")
    async def package_ask(request: Request, oid: int):
        p, redirect = need_person(request)
        if redirect:
            return redirect
        form = await request.form()
        delivery = form.get("delivery", "")
        zone_checks = {form[k]: int(form.get("check_" + k[5:]) or 0)
                       for k in form.keys() if k.startswith("zone_")}
        try:
            pid = desk.packages.ask(p, oid, Path(delivery), zone_checks)
        except (pk.PackageError, ck.CheckError, DeskError) as e:
            return RedirectResponse(f"/orders/{oid}/package?delivery={quote(delivery)}&error="
                                    + quote(str(e)), 303)
        return RedirectResponse(f"/packages/{pid}", 303)

    @app.get("/packages/{pid}", response_class=HTMLResponse)
    def package_detail(request: Request, pid: int, verified: str = ""):
        p, redirect = need_person(request)
        if redirect:
            return redirect
        try:
            pkg = desk.packages.get(pid)
        except pk.PackageError:
            return RedirectResponse("/orders", 303)
        readme = ""
        folder = desk.abs(pkg["folder"]) if pkg["folder"] else None
        if folder is not None and (folder / "README.txt").is_file():
            readme = (folder / "README.txt").read_text(encoding="utf-8")
        return page(request, "package.html", pkg=pkg, o=desk.order(pkg["order_id"]),
                    folder=str(folder) if folder else "", readme=readme, verified=verified,
                    job=next((j for j in desk.jobs() if j["kind"] == "package" and
                              json.loads(j["payload_json"]).get("package_id") == pid), None))

    @app.post("/packages/{pid}/verify")
    def package_verify(request: Request, pid: int):
        p, redirect = need_person(request)
        if redirect:
            return redirect
        try:
            problems = desk.packages.verify(pid)
        except pk.PackageError as e:
            problems = [str(e)]
        text = ("Read back just now: every file matches its checksum, and nothing else is in "
                "the folder." if not problems else "Read back just now: " + "; ".join(problems[:10]))
        return RedirectResponse(f"/packages/{pid}?verified=" + quote(text), 303)

    @app.get("/catalogue", response_class=HTMLResponse)
    def catalogue_page(request: Request, q: str = "", status: str = ""):
        p, redirect = need_person(request)
        if redirect:
            return redirect
        items = catalogue_list()
        if q:
            items = [i for i in items if q.lower() in i.name.lower() or q.lower() in
                     i.comment.lower() or q.lower() in i.where.lower()]
        if status:
            items = [i for i in items if i.status == status]
        return page(request, "catalogue.html", items=items, q=q, status=status,
                    configured=bool(settings.factory_workshop_dir), nav="catalogue")

    # ----- Library -----

    @app.get("/library", response_class=HTMLResponse)
    def library(request: Request, role: str = "", order: str = ""):
        p, redirect = need_person(request)
        if redirect:
            return redirect
        loops = desk.accepted_loops(int(order) if order.isdigit() else None)
        if role:
            loops = [lp for lp in loops if lp["role"] == role]
        rows = _ledger_rows(desk)
        approvals = {r["loop_id"]: r for r in rows if not ledger.is_correction(r)}
        corrections: dict[int, list[dict]] = {}
        for r in rows:
            if ledger.is_correction(r):
                corrections.setdefault(r["loop_id"], []).append(r)
        for lp in loops:
            lp["seconds"] = lp["length_samples"] / intake.SAMPLE_RATE
            lp["ledger"] = approvals.get(lp["id"])
            lp["corrections"] = corrections.get(lp["id"], [])
        return page(request, "library.html", loops=loops, role=role, order=order)

    @app.get("/library/ledger.jsonl")
    def ledger_file():
        path = settings.ledger_jsonl
        if not path.exists():
            return Response("", media_type="application/x-ndjson")
        return FileResponse(path, media_type="application/x-ndjson", filename="ledger.jsonl")

    # ----- audio -----

    @app.get("/audio/take/{i}")
    def audio_take(i: int):
        return _file(desk, desk.db.one("SELECT path FROM takes WHERE id=?", i))

    @app.get("/audio/split/{i}")
    def audio_split(i: int):
        return _file(desk, desk.db.one("SELECT path FROM splits WHERE id=?", i))

    @app.get("/audio/loop/{i}")
    def audio_loop(request: Request, i: int, view: str = "loop"):
        row = desk.db.one("SELECT path FROM loops WHERE id=?", i)
        if view == "loop":
            return _file(desk, row)
        if row is None or not row["path"] or not desk.abs(row["path"]).exists():
            return Response(status_code=404)
        path = desk.abs(row["path"])
        return _wav(request, _loop_view(str(path), path.stat().st_mtime_ns, view))

    @app.get("/api/status")
    def status():
        return JSONResponse({"open_tickets": len(desk.open_tickets()) + len(factory_tickets()),
                             "jobs": [{"id": j["id"], "kind": j["kind"], "status": j["status"]}
                                      for j in desk.jobs()],
                             # Changes with every runner stage, so watching pages reload.
                             "runner": desk.runner.stamp()})

    return app


def _order_from_form(form: dict) -> intake.OrderIn:
    """An order from the form fields the short form and a sheet's summary share."""
    cards = []
    for role in intake.ROLES:
        if role in intake.REQUIRED_ROLES or form.get(f"{role}_on"):
            cards.append(intake.CardIn(
                role=role,
                length_value=_num(form.get(f"{role}_length"), 0.0),
                pool_size=int(_num(form.get(f"{role}_pool"), 0)),
                target_lufs=_num(form.get(f"{role}_lufs"), None),
                instruments=form.get(f"{role}_instruments", ""),
                notes=form.get(f"{role}_notes", ""),
                matches_factory=bool(form.get(f"{role}_factory")),
            ))
    order = intake.OrderIn(
        zone=form.get("zone", ""),
        length_unit=form.get("length_unit", "s"),
        tempo_bpm=_num(form.get("tempo_bpm"), None),
        target=form.get("target", "venue"),
        generative_on=bool(form.get("generative_on")),
        cards=cards,
        vibe=form.get("vibe", ""),
        musical_key=form.get("musical_key", ""),
        client_name=form.get("client_name", ""),
        venue_name=form.get("venue_name", ""),
        notes=form.get("notes", ""),
        channels=int(_num(form.get("channels"), 1)),
        highpass_hz=(None if not form.get("highpass_on")
                     else _num(form.get("highpass_hz"), intake.HOUSE_HIGHPASS_HZ)),
        highpass_slope_db_oct=int(_num(form.get("highpass_slope"), 12)),
        pocket=({"freq_hz": _num(form.get("pocket_hz"), 2500.0),
                 "gain_db": _num(form.get("pocket_db"), -3.0),
                 "q": _num(form.get("pocket_q"), 0.7)} if form.get("pocket_on") else None),
        factory_project=form.get("factory_project", ""),
        factory_zone=form.get("factory_zone", ""),
        factory_lengths=_numbers(form.get("factory_lengths", "")),
    )
    return order


def _numbers(text: str) -> list[float]:
    """'29, 23 19' -> [29.0, 23.0, 19.0]; anything that isn't a number is skipped."""
    out = []
    for part in text.replace(",", " ").split():
        try:
            out.append(float(part))
        except ValueError:
            pass
    return out


def _num(v, default):
    try:
        return float(v) if v not in (None, "") else default
    except (TypeError, ValueError):
        return default


def _spend(desk: Desk, settings: Settings, oid: int) -> dict:
    return {
        "models": prompts.MODELS,
        "spent_order": desk.spent_order(oid),
        "spent_today": desk.spent_today(),
        "cap_order": settings.cap_order_usd,
        "cap_day": settings.cap_day_usd,
        "max_takes": settings.max_takes_per_request,
    }


def _runner_state(desk: Desk) -> dict:
    r = desk.runner
    return {"on": r.on, "paused": r.paused(), "spent_today": r.spent_today(),
            "cap_day": desk.s.runner_cap_day_usd, "running": r.running_stage,
            "model": desk.s.runner_model}


def _sheet_ctx(desk: Desk) -> dict:
    return {"runner": _runner_state(desk), "sheets": desk.runner.sheets.recent(),
            "sheet_cap": desk.runner.cap("sheet")}


def _lane(desk: Desk, oid: int) -> dict:
    r = desk.runner
    lane = r.lane(oid)
    stages = r.stages(oid) if lane else []
    gate = next((s for s in stages if s["kind"] == "specs_in_place"
                 and s["status"] == "waiting_person"), None)
    made = {s["stem_id"] for s in stages if s["kind"] == "make_stem"}
    return {"lane": lane, "stages": stages, "runner": _runner_state(desk),
            "lane_spent": r.spent_order(oid), "lane_cap": desk.s.runner_cap_order_usd,
            "stems_in_place": r.stems_in_place(oid) if gate else [], "specs_gate": gate,
            "comparisons": r.spec_comparisons(oid) if gate else [],
            "stems_made": made, "retryable": rn.RETRYABLE}


def _file(desk: Desk, row):
    if row is None or not row["path"]:
        return Response(status_code=404)
    path = desk.abs(row["path"])
    if not path.exists():
        return Response("This file was moved to _to_delete.", status_code=404)
    return FileResponse(path, media_type="audio/wav")


@lru_cache(maxsize=4)
def _loop_view(path: str, mtime_ns: int, view: str) -> bytes:
    """The join or three-times view of a loop. Kept for a moment: the player asks in ranges."""
    x, _ = cf.load(Path(path))
    return cf.to_wav_bytes(cf.join_preview(x) if view == "join" else cf.tiled(x, 3))


def _wav(request: Request, data: bytes) -> Response:
    """WAV made in memory, with byte ranges, so the player can seek before it has it all."""
    head = {"Accept-Ranges": "bytes", "Cache-Control": "no-store"}
    rng = request.headers.get("range", "")
    if rng.startswith("bytes=") and "," not in rng:
        a, _, b = rng[6:].partition("-")
        n = len(data)
        try:
            start, end = (n - int(b), n - 1) if not a else (int(a), int(b) if b else n - 1)
        except ValueError:
            start, end = 0, n - 1
        end = min(end, n - 1)
        if not 0 <= start <= end:
            return Response(status_code=416, headers={"Content-Range": f"bytes */{n}"})
        head["Content-Range"] = f"bytes {start}-{end}/{n}"
        return Response(data[start:end + 1], status_code=206, media_type="audio/wav", headers=head)
    return Response(data, media_type="audio/wav", headers=head)


def _ledger_rows(desk: Desk) -> list[dict]:
    return [json.loads(r["entry_json"]) for r in desk.db.all("SELECT entry_json FROM ledger")]

