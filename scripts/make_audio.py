"""Original background beds for the reels (CEO 2026-12-16): every reel was published with no audio track at all.
Synthesised from scratch with numpy (soft plucked notes + warm pad), so there is no licence or sample involved.
Run once:  python scripts/make_audio.py  -> assets/audio/bed1..3.m4a (16 s, faded and trimmed by gen.add_audio)."""
import os, subprocess, wave
import numpy as np
SR, T = 44100, 16.0
N = int(SR * T)
hz = lambda m: 440.0 * 2 ** ((m - 69) / 12)

def note(m, dur, vel):
    t = np.arange(int(SR * dur)) / SR; f = hz(m)
    s = sum(a * np.sin(2 * np.pi * f * k * t) * np.exp(-t * (1.6 + 1.5 * k)) for k, a in ((1, 1), (2, .35), (3, .12), (4, .05)))
    return vel * s * np.minimum(1, t / .008) * np.minimum(1, (dur - t) / .05)

def pad(ms, dur):
    t = np.arange(int(SR * dur)) / SR
    s = sum(np.sin(2 * np.pi * hz(m) * d * t) for m in ms for d in (.9985, 1.0015)) / (2 * len(ms))
    return s * np.minimum(1, t / 1.2) * np.minimum(1, (dur - t) / 1.2)

def bed(chords, step, seed):
    rng = np.random.default_rng(seed); L = np.zeros(N + SR * 4); R = L.copy(); bar = T / len(chords)
    for c, ch in enumerate(chords):
        p = pad(ch, min(bar + 1.2, T + 3 - c * bar)); i = int(c * bar * SR); L[i:i+len(p)] += .22 * p; R[i:i+len(p)] += .22 * p
        seq = [ch[0], ch[1], ch[2], ch[1] + 12, ch[2], ch[0] + 12, ch[2], ch[1]]
        for k in range(int(round(bar / step))):
            x = note(seq[k % 8] + 12, 2.4, .30 * (1 if k % 4 == 0 else .7) * rng.uniform(.88, 1))
            i = int((c * bar + k * step + rng.uniform(0, .008)) * SR); g = .5 + .25 * np.sin(k * 1.3)
            L[i:i+len(x)] += (1 - g) * 1.4 * x; R[i:i+len(x)] += g * 1.4 * x
    out = []
    for ch, taps in ((L, (.113, .197, .331)), (R, (.127, .211, .347))):  # small room echo
        w = ch.copy()
        for d, g in zip(taps, (.28, .18, .10)): n = int(d * SR); w[n:] += g * ch[:-n]
        out.append(w[:N])
    y = np.stack(out, 1); return y / np.abs(y).max() * .7

BEDS = {"bed1": ([[60, 64, 67], [57, 60, 64], [53, 57, 60], [55, 59, 62]], .5, 1),
        "bed2": ([[62, 65, 69], [58, 62, 65], [53, 57, 60], [60, 64, 67]], .4, 2),
        "bed3": ([[57, 60, 64], [53, 57, 60], [60, 64, 67], [55, 59, 62]], .5714285, 3)}
if __name__ == "__main__":
    d = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "assets", "audio"); os.makedirs(d, exist_ok=True)
    for name, a in BEDS.items():
        w = f"/tmp/{name}.wav"
        with wave.open(w, "wb") as f:
            f.setnchannels(2); f.setsampwidth(2); f.setframerate(SR); f.writeframes((bed(*a) * 32767).astype("<i2").tobytes())
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", w, "-af", "lowpass=f=6500,loudnorm=I=-16:TP=-2:LRA=7", "-ar", "44100",
                        "-c:a", "aac", "-b:a", "128k", os.path.join(d, name + ".m4a")], check=True)
