"""Splits one take into six stems. Runs inside the Demucs environment, not the app's.

The app calls this script by path with the Demucs environment's Python, so PyTorch never
loads into the app, and a crash here can't take the app down. It imports nothing from
orderdesk.

Demucs 4.0.1 pins torchaudio < 2.1, which has no build for Python 3.13. This script uses
only Demucs's model code (get_model, apply_model) and reads and writes audio with
soundfile, so torchaudio's audio I/O is never used.

Prints one JSON line on success: the stems written, the model, the device and timings.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("take")
    ap.add_argument("out_dir")
    ap.add_argument("--model", default="htdemucs_6s")
    ap.add_argument("--shifts", type=int, default=1)
    ap.add_argument("--overlap", type=float, default=0.25)
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()

    t0 = time.perf_counter()
    import numpy as np
    import soundfile as sf
    import torch
    import julius
    from demucs.apply import apply_model
    from demucs.pretrained import get_model

    # The random time shift Demucs applies is seeded, so a split can be repeated.
    random.seed(args.seed)
    torch.manual_seed(args.seed)
    model = get_model(args.model)
    model.eval()
    t_model = time.perf_counter()

    x, sr = sf.read(args.take, dtype="float32", always_2d=True)
    wav = torch.from_numpy(np.ascontiguousarray(x.T))
    if wav.shape[0] == 1:
        wav = wav.repeat(2, 1)
    elif wav.shape[0] > 2:
        wav = wav[:2]
    if sr != model.samplerate:
        wav = julius.resample_frac(wav, sr, model.samplerate)
    # Normalise as Demucs's own command line does, and undo it after.
    ref = wav.mean(0)
    mean, std = ref.mean(), ref.std() + 1e-8
    with torch.no_grad():
        out = apply_model(model, ((wav - mean) / std)[None], device="cpu", shifts=args.shifts,
                          split=True, overlap=args.overlap, progress=False)[0]
    out = out * std + mean
    t_split = time.perf_counter()

    os.makedirs(args.out_dir, exist_ok=True)
    stems = {}
    for name, src in zip(model.sources, out):
        path = os.path.join(args.out_dir, f"{name}.wav")
        # 32-bit float: separated stems can go past full scale, and conform levels them.
        sf.write(path, src.numpy().T, model.samplerate, subtype="FLOAT")
        stems[name] = path
    print(json.dumps({
        "stems": stems,
        "model": args.model,
        "sources": list(model.sources),
        "samplerate": model.samplerate,
        "shifts": args.shifts,
        "overlap": args.overlap,
        "seed": args.seed,
        "device": "cpu",
        "threads": torch.get_num_threads(),
        "take_seconds": round(x.shape[0] / sr, 2),
        "load_model_s": round(t_model - t0, 2),
        "split_s": round(t_split - t_model, 2),
        "total_s": round(time.perf_counter() - t0, 2),
        "torch": torch.__version__,
    }))
    return 0


if __name__ == "__main__":
    sys.exit(main())
