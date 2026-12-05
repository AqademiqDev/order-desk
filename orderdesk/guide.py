"""The path of an order, from order to package, and the one thing to do next.

It only reads what the desk already records. It decides nothing about sound: it points the
person at the next screen, and the person does the work there.
"""
from __future__ import annotations

from dataclasses import dataclass

from . import intake

DONE, NOW, WAIT, LATER, SKIP, OPTIONAL = "done", "now", "wait", "later", "skip", "optional"


@dataclass
class Step:
    key: str
    name: str
    state: str          # done, now, wait (the machine), later, skip, optional
    detail: str
    href: str


@dataclass
class Next:
    title: str
    detail: str
    href: str = ""
    button: str = ""


def facts(desk, oid: int) -> dict:
    """Counts the path needs, read from the desk."""
    o = desk.order(oid)
    cards = desk.cards(oid)
    accepted = desk.accepted_loops(oid)
    checks = desk.checks.for_order(oid)
    packages = desk.packages.for_order(oid)
    tickets = desk.open_tickets(oid)
    running = [j for j in desk.jobs() if desk._job_order(j) == oid]
    takes = desk.db.one("SELECT COUNT(*) AS n FROM takes WHERE order_id=?", oid)["n"]
    return {
        "oid": oid,
        "generative_on": bool(o["generative_on"]),
        "roles": len(cards),
        "places": sum(intake.gemini_slots(c["pool_size"]) for c in cards),
        "accepted": len(accepted),
        "takes": takes,
        "tickets": [{"id": t["id"], "kind": t["kind"]} for t in tickets],
        "running": [j["kind"] for j in running],
        "bundles": len(desk.sourcing.bundles(oid)),
        "sounds": len(desk.sourcing.for_order(oid)),
        "checks": len(checks),
        "checks_ready": sum(1 for c in checks if not desk.checks.eligible(c)),
        "check_waiting_ear": any(c["status"] == "done" and c["passed"] and not c["mixes"]
                                 for c in checks),
        "packages_done": sum(1 for p in packages if p["status"] == "done"),
        "last_package": next((p["id"] for p in packages if p["status"] == "done"), None),
        "factory": desk.runner.summary(oid),
    }


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def path(f: dict) -> tuple[list[Step], Next]:
    oid = f["oid"]
    base = f"/orders/{oid}"
    steps: list[Step] = [Step("order", "Order", DONE, _plural(f["roles"], "role"), base)]

    lane = f.get("factory")
    if lane:  # the runner's factory lane (step 3), when the order has one
        state = (NOW if lane["person"] else WAIT if lane["waiting"].startswith("the runner")
                 else DONE if lane["stems"] and lane["made"] >= lane["stems"] else LATER)
        steps.append(Step("factory", "Factory lane",
                          state, f"{lane['made']} of {_plural(lane['stems'], 'stem')} made",
                          base + "#factory"))

    if not f["generative_on"]:
        steps.append(Step("gemini", "Gemini takes", SKIP, "Generative audio off", base))
    elif "generate" in f["running"] or "split" in f["running"] or "conform_take" in f["running"]:
        steps.append(Step("gemini", "Gemini takes", WAIT, "The machine is working",
                          base + "/gemini"))
    elif f["places"] and f["accepted"] >= f["places"]:
        steps.append(Step("gemini", "Gemini takes", DONE,
                          f"{f['accepted']} of {f['places']} places filled", base + "/gemini"))
    elif f["takes"] == 0:
        steps.append(Step("gemini", "Gemini takes", NOW, "No takes yet", base + "/gemini"))
    else:
        steps.append(Step("gemini", "Gemini takes", NOW,
                          f"{f['accepted']} of {f['places']} places filled", base + "/gemini"))

    n_t = len(f["tickets"])
    steps.append(Step("listen", "Listen", NOW if n_t else DONE if f["accepted"] else LATER,
                      _plural(n_t, "ticket") + " waiting" if n_t else "Nothing waiting",
                      "/listen"))

    steps.append(Step("sources", "Recorded sounds",
                      DONE if f["bundles"] else OPTIONAL,
                      _plural(f["bundles"], "trial bundle") if f["bundles"]
                      else (_plural(f["sounds"], "sound") if f["sounds"] else "Only if a role needs one"),
                      base + "/sources"))

    if "engine_check" in f["running"]:
        steps.append(Step("check", "Engine check", WAIT, "The engine is running",
                          base + "/engine-check"))
    elif f["checks_ready"]:
        steps.append(Step("check", "Engine check", DONE,
                          _plural(f["checks_ready"], "zone") + " passed and heard",
                          base + "/engine-check"))
    else:
        steps.append(Step("check", "Engine check", NOW if f["accepted"] or not f["generative_on"]
                          else LATER,
                          "Check mixes wait for your ears" if f["check_waiting_ear"]
                          else _plural(f["checks"], "check") + ", none ready" if f["checks"]
                          else "Not run yet", base + "/engine-check"))

    if "package" in f["running"]:
        steps.append(Step("package", "Package", WAIT, "Being built", base + "/package"))
    elif f["packages_done"]:
        steps.append(Step("package", "Package", DONE, _plural(f["packages_done"], "package")
                          + " built", f"/packages/{f['last_package']}"))
    else:
        steps.append(Step("package", "Package", NOW if f["checks_ready"] else LATER,
                          "Not built yet", base + "/package"))

    return steps, _next(f, steps)


def _next(f: dict, steps: list[Step]) -> Next:
    oid = f["oid"]
    base = f"/orders/{oid}"
    if f["tickets"]:
        t = f["tickets"][0]
        n = len(f["tickets"])
        return Next("Listen", f"{_plural(n, 'listening ticket')} for this order "
                    f"{'waits' if n == 1 else 'wait'} for you. Only those sounds are held up.",
                    f"/listen/{t['id']}", "Open the ticket")
    lane = f.get("factory")
    if lane and lane["person"]:
        return Next("Factory lane", lane["waiting"] + ".", base + "#factory", "Open the lane")
    if f["running"]:
        return Next("The machine is working",
                    "This page updates by itself when the step is done. You can leave it open.")
    gem = next(s for s in steps if s.key == "gemini")
    if gem.state == NOW:
        if f["takes"] == 0:
            return Next("Ask Gemini for takes", "Pick the role and how many takes. The cost is "
                        "shown before anything is sent.", base + "/gemini", "Gemini takes")
        return Next("Fill the Gemini places", f"{f['accepted']} of {f['places']} places are "
                    "filled. Ask for more takes, or move on with what is accepted.",
                    base + "/gemini", "Gemini takes")
    if not f["checks_ready"]:
        if f["check_waiting_ear"]:
            return Next("Hear the check mixes", "The engine check ran. Its four mixes wait "
                        "for your ears on the Listen screen.", "/listen", "Open Listen")
        return Next("Run an engine check", "Pick the factory zone folder. The engine loads "
                    "it with this order's loops and renders four check mixes.",
                    base + "/engine-check", "Engine check")
    if not f["packages_done"]:
        return Next("Build the package", "Pick the factory delivery. Only zones whose check "
                    "passed and was heard go in.", base + "/package", "Package")
    return Next("Package built", "The package is ready to send. You send it; Order Desk "
                "never does.", f"/packages/{f['last_package']}", "Open the package")


__all__ = ["Step", "Next", "facts", "path"]
