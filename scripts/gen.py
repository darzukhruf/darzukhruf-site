"""Dar Zukhruf design generator v3 (fal.ai) — the "hands" of the design agent.
Modes:
  * specs in specs/run/*.json not yet in manifest  -> generate them (opening batches / manual runs)
  * otherwise: next slot (00/06/12/18 Riyadh); spec_json from the design agent's sheet for that slot
Per set: N photoreal slides (same room, different views) each with a real material card, + a final 2D plan slide.
Output: gen/<id>_<n>.jpg + manifest.json on the `media` branch; log.txt with diagnostics."""
import base64, csv, glob, io, json, os, re, subprocess, sys, time, datetime as dt, requests
from PIL import Image
sys.path.insert(0, os.path.dirname(__file__))
from render import card_html, plan_html, board_html, story_html, hero_html, end_card_html

OUT = sys.argv[1] if len(sys.argv) > 1 else "media"
SPEC_DIR = sys.argv[2] if len(sys.argv) > 2 else "site/specs/run"
KEY = os.environ.get("FAL_KEY", "").strip()
T2I = os.environ.get("T2I_MODEL", "").strip() or "fal-ai/nano-banana"
EDIT = os.environ.get("EDIT_MODEL", "").strip() or "fal-ai/nano-banana/edit"
REPO = os.environ.get("REPO", "darzukhruf/darzukhruf-site")
PLAN_CSV = "https://docs.google.com/spreadsheets/d/14RmR325nkLONa_PhRXNLEbjbQoZdrlOTTxM1CIm9XrQ/export?format=csv"
RIY = dt.timezone(dt.timedelta(hours=3))
BLOCK = []
LOG = []
def log(*a):
    s = " ".join(str(x) for x in a); print(s); LOG.append(s)
if not KEY:
    print("FAL_KEY not set; skipping."); sys.exit(0)
H = {"Authorization": f"Key {KEY}", "Content-Type": "application/json"}

def fal(model, payload, timeout=300):
    for attempt in range(2):
        try:
            r = requests.post(f"https://fal.run/{model}", headers=H, json=payload, timeout=timeout)
            if r.ok: return r.json()
            log("fal", model, r.status_code, r.text[:300])
            if r.status_code in (402, 403) and ("balance" in r.text.lower() or "locked" in r.text.lower()):
                BLOCK.append(r.text[:200]); return None  # account locked: no retry (CEO 18-11, incident 14)
        except Exception as ex:
            log("fal err", model, ex)
        time.sleep(4)
    return None

def fetch(url):
    r = requests.get(url, timeout=120); r.raise_for_status(); return r.content

# CEO 02-12 (incident 20): google/gemini-2.5-flash retired on OpenRouter and any-llm rejected image_url+image_urls together
# -> every hero failed QA silently. Send image_urls only, try several current models, skip dead ones for the rest of the run.
_VM = [m for m in [os.environ.get("VISION_MODEL", "").strip()] if m]
VISION = ([("openrouter/router/vision", {"model": m}) for m in _VM] +
          [("openrouter/router/vision", {"model": "google/gemini-3-flash-preview"}),  # calibrated for QA_MIN=7 (incident 21/22)
           ("fal-ai/any-llm/vision", {"model": "google/gemini-2.5-flash"}),
           ("openrouter/router/vision", {"model": "google/gemini-2.5-flash-lite"}),
           ("openrouter/router/vision", {"model": "openai/gpt-4.1-mini"}),
           ("openrouter/router/vision", {"model": "openai/gpt-4o-mini"}),
           ("fal-ai/any-llm/vision", {"model": "google/gemini-flash-1.5"})])
DEAD_V = set()
FAILED = []  # idents whose hero failed this run -> status.json (incident 20 prevention)
def vcall(prompt, urls):
    for ep, extra in VISION:
        k = (ep, extra.get("model"))
        if k in DEAD_V: continue
        j = fal(ep, {**extra, "prompt": prompt, "image_urls": urls}, timeout=120)
        txt = (j or {}).get("output") or ""
        m = re.search(r"\{.*\}", txt, re.S)
        if m:
            try:
                log("vision ok", ep, extra.get("model")); return json.loads(m.group(0)), ep
            except Exception: pass
        if j is None: DEAD_V.add(k)
    return None, None
def vision(prompt, url):
    return vcall(prompt, [url])

QA = ("You are a senior QA inspector for AI-generated interior photos of a Saudi design studio. You know the typical failures of "
  "image models. Inspect the image very carefully and reply ONLY JSON: "
  '{"photoreal":0-10,"artifacts":true|false,"major_artifacts":true|false,"issues":["short fixable problem", ...],"inappropriate":true|false,'
  '"item_visible":true|false,"point":[x,y],"reason":"short"}. '
  "Check this list of AI-generation errors: (1) bent, wavy or non-parallel lines in walls, ceilings, door/window frames, tiles, shelves; "
  "(2) inconsistent perspective / multiple vanishing points; (3) furniture with missing, extra, floating or merged legs, sofas/cushions "
  "melting into each other, objects fused into walls; (4) duplicated or cloned objects (two identical lamps/vases where one is expected), "
  "illogical symmetry; (5) impossible geometry: doors or windows that lead nowhere, stairs to nowhere, cabinets without space, "
  "unrealistic scale (tiny chairs, giant lamps); (6) wrong lighting: shadows in different directions, light with no source, glowing "
  "edges, reflections that do not match the room (mirrors, glossy floors); (7) garbled text, fake letters, random symbols, watermarks; "
  "(8) smeared, blurry, plastic/CGI or over-smooth textures, repeating texture tiles, tiles not aligned; (9) curtains, rugs or fabrics "
  "clipping through furniture; (10) electrical oddities (cables to nowhere, switches in impossible places); (11) over-saturation, HDR halos, "
  "noise. artifacts=true if ANY of these is visible. major_artifacts=true ONLY for obvious errors an ordinary viewer would notice "
  "on a phone screen without zooming: missing/extra/merged/floating furniture legs, duplicated or fused objects, garbled text, impossible "
  "doors/windows/geometry, clearly bent or wavy walls/frames, absurd scale, or melted/clipping fabric; slight imperfections (small line "
  "deviations, subtle shadow or reflection inconsistencies, slightly smooth textures, minor halos) are NOT major. issues = each problem found, written as a precise retouch instruction "
  "(e.g. 'straighten the left window frame', 'remove the duplicated vase on the right'). inappropriate: anything against Saudi public "
  "decency or culture (people, revealing clothing, nudity incl. art/statues, alcohol, crosses/idols, offensive symbols). "
  "photoreal: 10 = indistinguishable from a real professional photo. item_visible: whether this element is clearly visible. "
  "point: normalized [x,y] (0..1 from top-left) of the centre of: ")

# CEO 04-12 (incident 21): the only live grader (gemini-3-flash-preview) scores every repaired image 7 with minor nitpicks only
# (18/18 on 04-12 07:17 UTC) -> 05-12 heroes failed. Threshold 7 when major_artifacts is false; major errors still block.
QA_MIN = int(os.environ.get("QA_MIN", "7") or 7)
def qa_ok(q):
    major = q.get("major_artifacts", q.get("artifacts"))  # minor nitpicks are retouched but do not block publishing
    return q.get("photoreal", 0) >= QA_MIN and not major and not q.get("inappropriate") and q.get("item_visible", True)

def with_gate(q):
    """Incidents 31/36/38 (CEO 21-12): the publisher held slots that pass the CEO gate (T-20261218-06), so the verdict is written
    next to the untouched scores. Same rule as qa_ok minus item_visible (the publishing rule does not use it)."""
    ok = q.get("photoreal", 0) >= QA_MIN and not q.get("major_artifacts", q.get("artifacts")) and not q.get("inappropriate")
    why = f"photoreal={q.get('photoreal')} (min {QA_MIN}), major_artifacts={q.get('major_artifacts')}, inappropriate={q.get('inappropriate')}"
    return {"publish_gate": ("PASS" if ok else "HOLD") + " - CEO rule T-20261218-06 - " + why, **{k: v for k, v in q.items() if k != "publish_gate"}}

def to_jpg(raw, size=(1080, 1440)):
    im = Image.open(io.BytesIO(raw)).convert("RGB"); w, h = im.size; t = size[0] / size[1]
    if w / h > t: nw = int(h * t); im = im.crop(((w - nw) // 2, 0, (w - nw) // 2 + nw, h))
    else: nh = int(w / t); im = im.crop((0, (h - nh) // 2, w, (h - nh) // 2 + nh))
    b = io.BytesIO(); im.resize(size, Image.LANCZOS).save(b, "JPEG", quality=92); return b.getvalue()

STYLE = (" Shot as a real professional architectural interior photograph: full-frame camera, 24mm tilt-shift lens, natural "
         "daylight with warm practical lights, true-to-life materials and textures, straight verticals, realistic scale. "
         "Contemporary modern design, fully furnished and styled like a high-end interior magazine shoot: layered textures "
         "(wood, stone, boucle, linen, metal), styled decor (books, ceramics, vases, indoor plants, framed abstract art, throws, "
         "cushions), layered lighting (cove, pendant, wall and table lamps) and one confident accent colour; the room must feel "
         "lived-in and complete, never empty or sparse, but not cluttered. Richness comes ONLY from decor accessories placed on "
         "tables, shelves, walls and in corners: NEVER add, remove or move furniture pieces, doors or windows; the furniture "
         "list and the wall of each piece are exactly as given. "
         "Modest and family-friendly: no people, no statues or nude art, no alcohol, no religious symbols except Arabic "
         "geometric patterns, no text, no logos, no watermark.")

WALLS = dict(N="north", S="south", E="east", W="west")
FURN_EN = {"خزانة": "wardrobe", "زينة": "vanity", "كرسي": "chair", "شيزلونغ": "chaise longue", "جزيرة": "island",
           "كنبة": "sofa", "جلسة": "floor seating", "طاولة": "table", "تلفاز": "TV unit", "خزائن": "cabinets", "بنش": "bench",
           "إضاءة": "floor lamp", "مغسلة": "sink", "ثلاجة": "fridge", "قهوة": "coffee", "بار": "bar stools", "سرير": "bed"}

def furn_name(lb):
    hits = [en for ar, en in FURN_EN.items() if ar in lb]
    return (" ".join(dict.fromkeys(hits)) or "furniture piece") + f" ({lb})"

def wall_map(sp):
    """Which wall each piece stands against (nearest wall within 0.6 m), else centre. Same text goes into every photo prompt."""
    r = sp["room"]; W, L = float(r["w"]), float(r["l"]); walls = {k: [] for k in "NSEW"}; centre = []
    for o in sp.get("openings", []): walls[o["wall"]].append(o["type"])
    for f in sp.get("furniture", []):
        x, y, w, d = (float(f[k]) for k in ("x", "y", "w", "d"))
        dist = {"W": x, "E": W - (x + w), "S": y, "N": L - (y + d)}; k = min(dist, key=dist.get)
        (walls[k] if dist[k] <= 0.6 else centre).append(furn_name(f.get("label_ar", "")))
    parts = [f"{WALLS[k]} wall: " + ", ".join(v) for k, v in walls.items() if v]
    if centre: parts.append("centre of the room: " + ", ".join(centre))
    return "; ".join(parts)

def materials_text(sp):
    m = [f"{s.get('locate_en','element')} = {s['item'].get('name','')} by {s['item'].get('brand','')}" for s in sp.get("slides", []) if s.get("item")]
    return "; ".join(m)

def layout_text(sp):
    r = sp["room"]; s = f" The room is {r['w']} m wide, {r['l']} m long, ceiling height {r.get('h',3)} m."
    s += " FIXED LAYOUT (identical in every photo of this room, nothing added or moved): " + wall_map(sp) + "."
    mt = materials_text(sp)
    if mt: s += " FIXED MATERIALS AND COLOURS (identical in every photo): " + mt + "."
    return s

PRO_EDIT = os.environ.get("PRO_EDIT_MODEL", "").strip() or "fal-ai/nano-banana-pro/edit"
DIFF = ("Compare IMAGE 1 (reference) and IMAGE 2 of an interior. Reply ONLY JSON: "
        '{"same_room":true|false,"same_viewpoint":true|false,"angle_change_deg":0-180,"reason":"short"}. '
        "same_room = same space, furniture, materials and colours. same_viewpoint = the camera position/direction/framing is "
        "nearly the same (a crop, zoom or tiny shift of the same shot counts as same_viewpoint). Close-up detail shots of a "
        "different element count as a different viewpoint. same_room must be FALSE if, compared with the layout below, the floor "
        "material/colour or wall colour differs, any piece stands on a different wall, a piece is missing that should be in view, "
        "or furniture that is not in the layout appears (e.g. an extra sofa). Layout: ")

def different_view(ref_url, url, layout=""):
    j, _ = vcall(DIFF + (layout or "not given"), [ref_url, url])
    if j is None: return True, {"diff": "unchecked"}
    log("DIFF", json.dumps(j, ensure_ascii=False))
    return (j.get("same_room", True) and not j.get("same_viewpoint")), j

def gen_image(prompt, ref_url=None, locate="the main element", layout="", t2i=None):
    """Generate -> QA -> (repair -> QA) up to 2 times -> viewpoint check. Every generated or edited image passes QA."""
    for attempt in range(3):
        if ref_url:
            model = PRO_EDIT if attempt == 2 else EDIT
            j = fal(model, {"prompt": prompt, "image_urls": [ref_url], "num_images": 1, "aspect_ratio": "3:4", "output_format": "jpeg"})
        else: j = fal(t2i or T2I, {"prompt": prompt, "num_images": 1, "aspect_ratio": "3:4", "output_format": "jpeg"})
        url = (((j or {}).get("images") or [{}])[0]).get("url")
        if not url: continue
        q, ep = vision(QA + locate, url)
        if q is None:
            log("QA unavailable -> rejecting (never publish unchecked)"); continue
        log("QA", json.dumps(q, ensure_ascii=False))
        repairs = 0
        while not qa_ok(q) and not q.get("inappropriate") and q.get("issues") and repairs < 2:
            repairs += 1
            fix = "; ".join(i if isinstance(i, str) else json.dumps(i, ensure_ascii=False) for i in q["issues"][:5])
            r = fal(EDIT, {"prompt": "Retouch this interior photograph. Fix ONLY these problems: " + fix + ". Keep the composition, "
                           "camera, furniture, materials, colours and lighting identical. Result must look like a real professional photo, "
                           "no text, no people.", "image_urls": [url], "num_images": 1, "aspect_ratio": "3:4", "output_format": "jpeg"})
            u2 = (((r or {}).get("images") or [{}])[0]).get("url")
            if not u2: break
            q2, _ = vision(QA + locate, u2)
            if q2 is None: break
            log("REPAIR", repairs, fix, "->", json.dumps(q2, ensure_ascii=False))
            url, q = u2, q2
        if not qa_ok(q): log("rejected after repairs:", q.get("reason")); continue
        if ref_url:
            dv, dj = different_view(ref_url, url, layout); q["diff"] = dj
            if not dv: log("rejected: same viewpoint or different room"); continue
        q["raw"] = url
        return url, q
    return None, None

def to_vertical(path_in, path_out):
    """3:4 card slide -> 9:16 story frame (1080x1920): blurred, darkened fill behind the full slide."""
    from PIL import ImageFilter, ImageEnhance
    im = Image.open(path_in).convert("RGB")
    bg = im.resize((1080, 1920)).filter(ImageFilter.GaussianBlur(40)); bg = ImageEnhance.Brightness(bg).enhance(0.55)
    fg = im.resize((1080, int(im.height * 1080 / im.width)))
    bg.paste(fg, (0, (1920 - fg.height) // 2)); bg.save(path_out, "JPEG", quality=90)

def make_vertical(ident, files):
    """Stories (first 3 photos) + one reel (all photos + plan, crossfades). Reuses the same images: no new generation."""
    stories, frames = [], []
    for i, f in enumerate(files):
        out = f"gen/{ident}_v{i+1}.jpg"; to_vertical(os.path.join(OUT, f), os.path.join(OUT, out)); frames.append(out)
        if i < 3 and not f.endswith("_plan.jpg"): stories.append(out)
    reel = f"gen/{ident}_reel.mp4"; d, x = 3.2, 0.6
    try:
        args = ["ffmpeg", "-y", "-loglevel", "error"]
        for fr in frames: args += ["-loop", "1", "-t", str(d), "-i", os.path.join(OUT, fr)]
        chain, last = [], "[0:v]"
        for i in range(1, len(frames)):
            chain.append(f"{last}[{i}:v]xfade=transition=fade:duration={x}:offset={i*(d-x):.2f}[x{i}]"); last = f"[x{i}]"
        args += ["-filter_complex", ";".join(chain) + f";{last}format=yuv420p,fps=30[v]" if chain else f"[0:v]format=yuv420p,fps=30[v]",
                 "-map", "[v]", "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-movflags", "+faststart", os.path.join(OUT, reel)]
        subprocess.run(args, check=True, timeout=300)
    except Exception as ex:
        log("reel failed", ex); reel = None
    return stories, reel

def build_multi(spec, browser, ident, slot=None):
    slides = spec["slides"]; total = len(slides) + 1
    base = spec["scene_en"].strip() + layout_text(spec)
    master_url, q0 = gen_image("Photorealistic photograph of " + base + " View: " + slides[0]["view_en"] + "." + STYLE,
                               locate=slides[0].get("locate_en", "the main wall"))
    if not master_url: log("master failed", ident); return None
    shots = [(master_url, q0)]
    for s in slides[1:]:
        u, q = gen_image("NEW CAMERA POSITION. This is the same room as the reference photo (identical layout, furniture, materials, "
                         "colours and lighting), but photographed from a COMPLETELY DIFFERENT viewpoint — do NOT reuse the reference "
                         f"framing or direction. New shot: {s['view_en']}." + layout_text(spec) + " Show the parts of the room "
                         "that are not visible in the reference EXACTLY as described in the fixed layout, and keep at least one element "
                         "that is also visible in the reference photo in frame so it reads as the same room. Do not invent extra furniture."
                         + STYLE, master_url, s.get("locate_en", "the main element"), wall_map(spec) + " | materials: " + materials_text(spec))
        shots.append((u, q) if u else (None, None))
    os.makedirs(os.path.join(OUT, "gen"), exist_ok=True)
    page = browser.new_page(viewport={"width": 1080, "height": 1440})
    files, qas, materials, n = [], [], [], 0
    for s, (u, q) in zip(slides, shots):
        if not u: continue
        n += 1; photo = to_jpg(fetch(u))
        pt = (q or {}).get("point")
        if not s["item"].get("hex") and pt and s["item"].get("sample_color", True):
            try:  # swatch = colour sampled from the image at the marked point ("أقرب درجة")
                im = Image.open(io.BytesIO(photo)).convert("RGB"); x, y = int(pt[0] * 1080), int(pt[1] * 1440)
                c = im.crop((max(0, x - 20), max(0, y - 20), min(1080, x + 20), min(1440, y + 20))).resize((1, 1), Image.BOX).getpixel((0, 0))
                s["item"]["hex"] = "#%02X%02X%02X" % c
            except Exception: pass
        page.set_content(card_html(photo, s["item"], (q or {}).get("point"), n, total), wait_until="networkidle")
        page.wait_for_timeout(300)
        fn = f"gen/{ident}_{n}.jpg"; page.screenshot(path=os.path.join(OUT, fn), type="jpeg", quality=90)
        files.append(fn); qas.append(q); materials.append(s["item"])
    if n < 2: log("too few slides", ident); page.close(); return None
    n += 1; page.set_content(plan_html(spec, n, n), wait_until="networkidle"); page.wait_for_timeout(300)
    fn = f"gen/{ident}_{n}_plan.jpg"; page.screenshot(path=os.path.join(OUT, fn), type="jpeg", quality=92); files.append(fn)
    page.close()
    if n != total:  # renumber badge mismatch is cosmetic; keep as is
        log("note: some slides dropped", ident)
    try: stories, reel = make_vertical(ident, files)
    except Exception as ex: log("vertical failed", ex); stories, reel = [], None
    raw = f"https://raw.githubusercontent.com/{REPO}/media/"
    return {"id": ident, "slot": slot or spec.get("slot") or "opening", "title_ar": spec.get("title_ar"),
            "space_ar": spec.get("space_ar"), "style_ar": spec.get("style_ar"), "palette_ar": spec.get("palette_ar"),
            "room": spec["room"], "materials": materials, "qa": qas, "notes": spec.get("notes_ar", ""),
            "images": [f"https://raw.githubusercontent.com/{REPO}/media/{f}" for f in files],
            "stories": [raw + f for f in stories], "reel": (raw + reel) if reel else None,
            "created_riyadh": dt.datetime.now(RIY).strftime("%Y-%m-%d %H:%M")}

HERO_T2I = os.environ.get("HERO_MODEL", "").strip() or "fal-ai/gpt-image-2"  # owner 21-11: model test winner (2/6 failed checks vs 5/6)
LOCATE = ("Reply ONLY JSON {\"items\":[{\"x\":0.5,\"y\":0.5,\"hex\":\"#RRGGBB\"},...]} — one item per element below, same order: "
          "x = horizontal and y = vertical position, normalized (0..1 from top-left), of the centre of a clean, evenly lit patch of that element (not a shadow, highlight, window or "
          "another object; for a floor: bare floor well away from any rug or carpet, never the rug); hex = the element's own base colour as a person would name it, with the warm or cool light cast removed (a green wall under warm light stays green); null if not visible. Elements: ")

def _hex(c): return "#%02X%02X%02X" % tuple(int(v) for v in c[:3])
def _rgb(h):
    h = (h or "").lstrip("#"); return tuple(int(h[i:i+2], 16) for i in (0, 2, 4)) if len(h) == 6 else None

def _patch(im, fx, fy):
    x, y = int(min(max(fx, 0), 1) * (im.width - 1)), int(min(max(fy, 0), 1) * (im.height - 1))
    px = sorted(im.crop((max(0, x - 30), max(0, y - 30), min(im.width, x + 30), min(im.height, y + 30))).getdata(), key=sum)
    mid = px[len(px) // 4: 3 * len(px) // 4] or px
    return tuple(sum(c[i] for c in mid) / len(mid) for i in range(3))

def _norm(fx, fy, im):
    """0-1, 0-1000 or pixels -> 0-1. gemini-3 also mixes units in one answer ({"x": 0.46, "y": 956}), so each axis is scaled alone (CEO 16-12)."""
    if max(fx, fy) > 1000: return (fx / im.width if fx > 1.5 else fx, fy / im.height if fy > 1.5 else fy)
    return (fx / 1000 if fx > 1.5 else fx, fy / 1000 if fy > 1.5 else fy)

def _edge(c, band=10):
    """CEO 17-12: a crop that straddles two materials (rug edge on a wood floor) has a sharp jump between neighbouring bands."""
    g = c.convert("L"); rows = [v for v in g.resize((1, g.height // band), Image.BOX).getdata()]; cols = [v for v in g.resize((g.width // band, 1), Image.BOX).getdata()]
    return max(abs(a - b) for l in (rows, cols) for a, b in zip(l, l[1:]))

def texture(im, it, r=55, tol=135):
    """CEO 16-12: floor / counter / cladding circles show a real crop of the element instead of a flat (often blank white) colour.
    Only large surfaces (located points on sofas and lamps were off in testing), and only when the crop is close to the model's own colour reading; otherwise None = flat colour as before."""
    vh = _rgb(it.get("hex") if isinstance(it.get("hex"), str) else None)
    if not vh or it.get("x") is None or it.get("y") is None: return None
    fx, fy = _norm(float(it["x"]), float(it["y"]), im); c = _patch(im, fx, fy)
    if sum((a - b) ** 2 for a, b in zip(c, vh)) ** 0.5 > tol: return None
    x, y = min(max(int(fx * im.width), r), im.width - r), min(max(int(fy * im.height), r), im.height - r)
    if _edge(im.crop((x - r, y - r, x + r, y + r))) > 22: log("texture rejected: edge inside the crop", it); return None
    b = io.BytesIO(); im.crop((x - r, y - r, x + r, y + r)).save(b, "JPEG", quality=92); return base64.b64encode(b.getvalue()).decode()

def pick_swatch(im, it, tol=40):
    """Incident 28 (CEO 15-12): gemini-3 answers "point" as [y, x], so swatches were sampled from the wrong object
    (green wall -> brown circle, beige floor -> dark brown). x/y are now asked by name; a bare "point" is tried as [y, x]
    first, then [x, y]. The first sample within tol of the model's own colour reading wins, otherwise the reading itself is used."""
    vh, cands = _rgb(it.get("hex") if isinstance(it.get("hex"), str) else None), []
    try:
        if it.get("x") is not None and it.get("y") is not None: pts = [(float(it["x"]), float(it["y"]))]
        else:
            pt = it.get("point") or []
            pts = [(float(pt[1]), float(pt[0])), (float(pt[0]), float(pt[1]))] if len(pt) == 2 else []
        for fx, fy in pts:  # 0-1, 0-1000 or pixels
            fx, fy = _norm(fx, fy, im)
            cands.append(_patch(im, fx, fy))
    except Exception as ex: log("swatch point bad", it, ex)
    dist = lambda c: sum((a - b) ** 2 for a, b in zip(c, vh)) ** 0.5
    if vh:
        # 15-12 evening: under warm light the raw pixels of a sage wall are olive-brown (R>G) and the isolated circle reads brown,
        # so a sample whose dominant channel differs from the model's reading is rejected in favour of the reading
        top = lambda c: max(range(3), key=lambda i: c[i])
        out = next((c for c in cands if dist(c) <= tol and top(c) == top(vh)), vh)
    else: out = cands[0] if cands else None
    log("swatch", json.dumps(it, ensure_ascii=False), "->", _hex(out) if out else None)
    return _hex(out) if out else None

def shoot(page, html, path, w=1080, h=1440):
    page.set_viewport_size({"width": w, "height": h}); page.set_content(html, wait_until="networkidle")
    page.wait_for_timeout(500); page.screenshot(path=path, type="jpeg", quality=91)

def reel_sec(ident):
    """E-29 (T-20261115-03): reels on even calendar days are short loops (2.4 s per frame, ~8 s total) to test completion rate;
    odd days keep 3.4 s (~12 s). Any parsing problem -> the normal length."""
    try: return 2.4 if int(ident[8:10]) % 2 == 0 else 3.4
    except Exception: return 3.4

def asks_size(ident):
    """E-63 (CEO 21-12): 21:30 TikTok slots 21-27 Dec 2026 end on "write your room size in the comments"; every other reel keeps /149."""
    return "2026-12-21" <= str(ident)[:10] <= "2026-12-27" and str(ident)[10:15] == "_2130"

def asks_ref(ident):
    """cref (CEO 27-12, T-20261227-02): from the 2026-12-28 slots every reel ends on "send us the design you liked + your room size in DM" (same CTA as the caption)."""
    return str(ident)[:10] >= "2026-12-28"

def reel_reveal(ident):
    """E-35 (CEO 16-11): from slots dated 2026-11-23 (after E-29 ends) the reel opens on the 2D plan with the hook,
    then reveals the photo (circle-open transition), then board and end card. Earlier slots keep the old order.
    E-61 (CEO 09-12): from slots dated 2026-12-10 the reel opens on the PHOTO with the hook again (TikTok is video-only
    since 06-12 and video median fell 144 -> 106 while the plan-first opening became the first frame)."""
    try: return "2026-11-23" <= ident[:10] < "2026-12-10"
    except Exception: return False

def reel_from(frames, out, kb=True, d=3.4, first_tr="fade"):
    """Reel with crossfades. kb=True adds a slow Ken Burns zoom/pan to every photo frame (E-26, T-20261114-04);
    the WhatsApp end card (_rend.jpg) stays static so its text is readable. Any ffmpeg error -> static fallback."""
    x, fps = 0.6, 30
    args = ["ffmpeg", "-y", "-loglevel", "error"]
    for fr in frames: args += ["-framerate", str(fps), "-loop", "1", "-t", str(d), "-i", fr]
    pre, src = [], []
    for i, fr in enumerate(frames):
        if kb and not fr.endswith("_rend.jpg"):
            n = int(d * fps); zin = i % 2 == 0  # alternate zoom-in / zoom-out, drift direction alternates too
            z = f"1+0.07*on/{n}" if zin else f"1.07-0.07*on/{n}"
            px = "(iw-iw/zoom)/2" if i % 4 < 2 else f"(iw-iw/zoom)*on/{n}"
            pre.append(f"[{i}:v]scale=2160:3840,zoompan=z='{z}':x='{px}':y='(ih-ih/zoom)/2':d=1:s=1080x1920:fps={fps},setsar=1[k{i}]")
        else:
            pre.append(f"[{i}:v]scale=1080:1920,setsar=1,fps={fps}[k{i}]")
        src.append(f"[k{i}]")
    chain, last = [], src[0]
    for i in range(1, len(frames)):
        tr = first_tr if i == 1 else "fade"
        chain.append(f"{last}{src[i]}xfade=transition={tr}:duration={x}:offset={i*(d-x):.2f}[x{i}]"); last = f"[x{i}]"
    fc = ";".join(pre + chain + [f"{last}format=yuv420p[v]"])
    enc = ["-map", "[v]", "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-movflags", "+faststart", out]
    try:
        subprocess.run(args + ["-filter_complex", fc] + enc, check=True, timeout=300)
    except Exception as ex:
        if first_tr != "fade":
            log("reveal transition failed, plain fade", ex); return reel_from(frames, out, kb=kb, d=d)
        if not kb: raise
        log("ken burns failed, static reel", ex); reel_from(frames, out, kb=False, d=d)

AUDIO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "assets", "audio")

def add_audio(path, ident):
    """CEO 16-12: every reel until the 2026-12-16 21:30 slot was published with NO audio stream. Adds one of our own beds
    (scripts/make_audio.py) with a fade in/out. The beds alternate by slot. Any problem -> the silent reel is kept as it was."""
    tmp = path + ".a.mp4"
    try:
        beds = sorted(f for f in os.listdir(AUDIO) if f.endswith(".m4a"))
        k = int(ident[8:10]) * 2 + (1 if ident[11:13] >= "18" else 0) if ident[8:10].isdigit() else 0
        dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                                   check=True, capture_output=True, text=True, timeout=60).stdout.strip())
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", path, "-stream_loop", "-1", "-i", os.path.join(AUDIO, beds[k % len(beds)]),
                        "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac", "-b:a", "128k", "-t", f"{dur:.3f}",
                        "-af", f"afade=t=in:d=0.15,afade=t=out:st={max(0, dur - 1.2):.2f}:d=1.2", "-movflags", "+faststart", tmp],
                       check=True, timeout=120)
        os.replace(tmp, path); log("audio", ident, beds[k % len(beds)], f"{dur:.1f}s"); return True
    except Exception as ex:
        log("audio failed, silent reel kept", ident, ex)
        if os.path.exists(tmp): os.remove(tmp)
        return False

def is_client(spec, ident):
    return str(ident).startswith("client-") or bool(spec.get("do_not_publish"))

def openings_text(sp):
    """Client designs: state the exact doors/windows so the model adds no extra opening (sample 16-11 had an extra side door)."""
    per = {}
    for o in sp.get("openings", []):
        per.setdefault(o["wall"], []).append(f"one {o['type']} {o.get('width', '')} m wide")
    if not per: return ""
    return (" EXACT OPENINGS OF THE ROOM (there are NO other doors, windows, arches or openings anywhere): "
            + "; ".join(f"{WALLS[k]} wall: " + ", ".join(v) for k, v in per.items())
            + "; every other wall is a solid wall without any door or window.")

ACCURACY = ("You check an interior design photo against the client's list of doors and windows. Judge ONLY what is clearly "
            "visible; walls outside the frame are unknown, not errors. Do NOT judge furniture, colours, rugs, lamps or decor. "
            "Reply ONLY JSON: {\"ok\":true|false,\"problems\":[\"precise retouch instruction\", ...]}. ok=false ONLY if a door, "
            "window, arch or opening is visible that is not in the list (e.g. a second door), or a clearly forbidden item is visible. "
            "problems = how to remove each one (e.g. 'remove the door on the right wall and continue the plain wall'). Never ask to ADD "
            "anything: a listed door or window that is not visible is NOT an error. List: ")

def accuracy_fix(url, sp, plan_txt, locate):
    """Client designs only: openings/forbidden-items check; a retouch is kept ONLY if it passes QA and the re-check.
    Advisory: the client designer agent does the full plan-vs-photo review before delivery."""
    ops = openings_text(sp) or "not given"
    ask = ACCURACY + ops + (" Forbidden: " + sp["avoid_en"] if sp.get("avoid_en") else "")
    chk, _ = vision(ask, url)
    if chk is None: chk, _ = vision(ask, url)  # one retry: "unavailable" blocked a clean sample on 17-11
    if chk is None: return url, {"ok": None, "problems": ["accuracy check unavailable"]}
    log("ACCURACY", json.dumps(chk, ensure_ascii=False))
    def _drop_adds(c):  # the checker must only remove; "add …" requests are hallucinated misses, not errors
        if c and c.get("problems"):
            c["problems"] = [x for x in c["problems"] if not str(x).strip().lower().startswith("add ")]
            if not c["problems"]: c["ok"] = True
        return c
    chk = _drop_adds(chk)
    for i in range(2):
        if chk.get("ok") or not chk.get("problems"): break
        fix = "; ".join(str(x) for x in chk["problems"][:3])
        r = fal(EDIT, {"prompt": "Retouch this interior photograph. Fix ONLY these problems: " + fix + ". Keep everything else "
                       "identical; real professional photo, no text, no people.", "image_urls": [url], "num_images": 1,
                       "aspect_ratio": "3:4", "output_format": "jpeg"})
        u2 = (((r or {}).get("images") or [{}])[0]).get("url")
        if not u2: break
        q2, _ = vision(QA + locate, u2)
        c2, _ = vision(ask, u2); c2 = _drop_adds(c2)
        log("ACCURACY retouch", i, json.dumps(c2, ensure_ascii=False))
        if q2 and qa_ok(q2) and c2 and c2.get("ok"): return u2, c2
    return url, chk

def single_reel(page, ident, files, hook):
    """Stories + reel of a single post from its already rendered images (no generation). Also used to rebuild a flagged reel."""
    stories, frames = [], []
    reveal = len(files) == 3 and reel_reveal(ident); hook_i = 2 if reveal else 0
    for i, f in enumerate(files):
        b = open(os.path.join(OUT, f), "rb").read()
        sv = f"gen/{ident}_s{i+1}.jpg"; shoot(page, story_html(b), os.path.join(OUT, sv), 1080, 1920)
        if i < 2: stories.append(sv)
        rv = f"gen/{ident}_r{i+1}.jpg"; shoot(page, story_html(b, hook if i == hook_i else None), os.path.join(OUT, rv), 1080, 1920)
        frames.append(os.path.join(OUT, rv))
    if reveal and len(frames) == 3: frames = [frames[2], frames[0], frames[1]]  # E-35: plan -> photo -> board
    try:  # E-22: WhatsApp end card as the last reel frame (never blocks the reel if it fails)
        ec = os.path.join(OUT, f"gen/{ident}_rend.jpg"); shoot(page, end_card_html(asks_size(ident), asks_ref(ident)), ec, 1080, 1920); frames.append(ec)
    except Exception as ex: log("end card failed", ex)
    reel = f"gen/{ident}_reel.mp4"
    rsec = reel_sec(ident)
    try: reel_from(frames, os.path.join(OUT, reel), d=rsec, first_tr=("circleopen" if reveal else "fade"))
    except Exception as ex: log("reel failed", ex); reel = None
    if reel: add_audio(os.path.join(OUT, reel), ident)
    for fr in frames:
        try: os.remove(fr)
        except Exception: pass
    return stories, reel, rsec, reveal

def build_single(spec, browser, ident, slot=None):
    """One strong hero photo + material board + (optional) 2D plan; stories and a reel from the same three images.
    Client designs (id client-… / do_not_publish) also get: exact-openings prompt, plan-vs-photo accuracy check,
    up to 2 extra views of the same room (extra_views_en) and a delivery PDF."""
    mats = [dict(m) for m in spec.get("materials", [])][:4]
    client = is_client(spec, ident)
    lay = layout_text({**spec, "slides": [{"locate_en": m.get("locate_en", "element"), "item": m} for m in mats]})
    if client: lay += openings_text(spec) + (" Strictly absent from the image: " + spec["avoid_en"] + "." if spec.get("avoid_en") else "")
    prompt = ("Photorealistic photograph of " + spec["scene_en"].strip() + lay + " View: " + spec.get("view_en", "wide shot from the entrance") + "." + STYLE)
    locate = (mats[0].get("locate_en") if mats else "the main element")
    url, q = gen_image(prompt, locate=locate, t2i=HERO_T2I)
    if not url: log("hero failed", ident); FAILED.append(ident); return None
    if client:
        url, chk = accuracy_fix(url, spec, lay, locate)
        if chk and chk.get("ok") is False:  # one fresh hero, keep the better one
            u2, q2 = gen_image(prompt, locate=locate, t2i=HERO_T2I)
            if u2:
                u2, c2 = accuracy_fix(u2, spec, lay, locate)
                if c2 and c2.get("ok"): url, q, chk = u2, q2, c2
        q["accuracy"] = chk; q["raw"] = url
    photo = to_jpg(fetch(url))
    tex = {}
    try:  # swatches: median colour of a patch at the located point, cross-checked with the vision model's colour reading
        res, _ = vision(LOCATE + "; ".join(m.get("locate_en", "element") for m in mats), url)
        items = (res or {}).get("items") or []
        im = Image.open(io.BytesIO(photo)).convert("RGB")
        for m, it in zip(mats, items):
            if m.get("hex") or not isinstance(it, dict): continue
            m["hex"] = pick_swatch(im, it) or m.get("hex")
            try:
                if any(k in str(m.get("type_ar")) for k in ("أرضية", "سطح", "واجهة")): tex[mats.index(m)] = texture(im, it)
            except Exception as ex: log("texture skipped", ex)
    except Exception as ex: log("swatch sampling failed", ex)
    os.makedirs(os.path.join(OUT, "gen"), exist_ok=True)
    page = browser.new_page(); files = []
    with_plan = spec.get("include_plan", True) and spec.get("room"); total = 3 if with_plan else 2
    f1 = f"gen/{ident}_1.jpg"; shoot(page, hero_html(photo), os.path.join(OUT, f1)); files.append(f1)
    f2 = f"gen/{ident}_2_board.jpg"; shoot(page, board_html(spec, photo, mats, 2, total, tex), os.path.join(OUT, f2)); files.append(f2)
    if with_plan:
        f3 = f"gen/{ident}_3_plan.jpg"; shoot(page, plan_html(spec, 3, 3), os.path.join(OUT, f3)); files.append(f3)
    if client:  # paid-client delivery: extra views + PDF, no stories/reel (never published)
        views, vqa = [], []
        for k, v in enumerate((spec.get("extra_views_en") or [])[:2]):
            vp = ("Same room, same furniture, materials, colours and lighting as the reference photo; only the camera moves. "
                  "New viewpoint: " + v + "." + lay + STYLE)
            vu, vq = gen_image(vp, ref_url=url, locate=locate, layout=lay)
            if not vu: log("extra view failed", k); continue
            vu, vc = accuracy_fix(vu, spec, lay, locate); vq["accuracy"] = vc
            fv = f"gen/{ident}_1{'bc'[k]}_view.jpg"; shoot(page, hero_html(to_jpg(fetch(vu))), os.path.join(OUT, fv)); views.append(fv); vqa.append(vq)
        pdf = None
        try:
            from client_pdf import build_pdf
            pdf = f"gen/{ident}.pdf"; build_pdf(page, spec, OUT, files, views, mats, os.path.join(OUT, pdf))
        except Exception as ex: log("client pdf failed", repr(ex)); pdf = None
        page.close(); raw = f"https://raw.githubusercontent.com/{REPO}/media/"
        return {"id": ident, "format": "single", "client": True, "do_not_publish": True, "category": spec.get("category", "residential"),
                "slot": "client (لا يُنشر)", "title_ar": spec.get("title_ar"), "space_ar": spec.get("space_ar"), "style_ar": spec.get("style_ar"),
                "palette_ar": spec.get("palette_ar"), "room": spec.get("room"), "materials": mats, "qa": [q] + vqa,
                "accuracy_ok": all((x.get("accuracy") or {}).get("ok") for x in [q] + vqa),
                "images": [raw + f for f in files], "views": [raw + f for f in views], "pdf": (raw + pdf) if pdf else None,
                "created_riyadh": dt.datetime.now(RIY).strftime("%Y-%m-%d %H:%M")}
    stories, reel, rsec, reveal = single_reel(page, ident, files, spec.get("reel_hook_ar")); page.close()
    raw = f"https://raw.githubusercontent.com/{REPO}/media/"
    return {"id": ident, "format": "single", "category": spec.get("category", "residential"), "slot": slot or spec.get("slot") or "manual",
            "title_ar": spec.get("title_ar"), "space_ar": spec.get("space_ar"), "style_ar": spec.get("style_ar"),
            "palette_ar": spec.get("palette_ar"), "reel_hook_ar": spec.get("reel_hook_ar"), "room": spec.get("room"),
            "materials": mats, "qa": [with_gate(q)], "notes": spec.get("notes_ar", ""), "images": [raw + f for f in files],
            "stories": [raw + f for f in stories], "reel": (raw + reel) if reel else None, "reel_frame_sec": rsec, "reel_order": ("reveal" if reveal else "normal"),
            "created_riyadh": dt.datetime.now(RIY).strftime("%Y-%m-%d %H:%M")}

def build_plan_only(spec, browser, ident, slot=None):
    """E-47 (CEO 19-11): fal blocked -> a no-photo carousel the publisher can still post: 2D plan + material board
    (plan as thumbnail). Rendered locally with Playwright only. Marked plan_only so a real design replaces it if fal returns."""
    if not spec.get("room"): return None
    mats = [dict(m) for m in spec.get("materials", [])][:4]
    os.makedirs(os.path.join(OUT, "gen"), exist_ok=True); page = browser.new_page()
    f1 = f"gen/{ident}_1_plan.jpg"; shoot(page, plan_html(spec, 1, 2), os.path.join(OUT, f1))
    f2 = f"gen/{ident}_2_board.jpg"; shoot(page, board_html(spec, open(os.path.join(OUT, f1), "rb").read(), mats, 2, 2), os.path.join(OUT, f2))
    page.close(); raw = f"https://raw.githubusercontent.com/{REPO}/media/"
    return {"id": ident, "format": "single", "plan_only": True, "category": spec.get("category", "residential"), "slot": slot or "manual",
            "title_ar": spec.get("title_ar"), "space_ar": spec.get("space_ar"), "style_ar": spec.get("style_ar"),
            "palette_ar": spec.get("palette_ar"), "room": spec.get("room"), "materials": mats, "qa": [],
            "notes": "مخطط ولوحة مواد فقط (fal مقفول) — بلا صورة واقعية", "images": [raw + f1, raw + f2], "stories": [], "reel": None,
            "created_riyadh": dt.datetime.now(RIY).strftime("%Y-%m-%d %H:%M")}

def build_client_plan_only(spec, browser, ident):
    """T-20261122-03 (E-49 «البداية السريعة 149»): paid client, plan_only spec -> 2D plan + material board (no fal,
    no carousel counter) + delivery PDF. Client branch only; the posts path is untouched."""
    if not spec.get("room"): log("client plan_only without room", ident); return None
    mats = [dict(m) for m in spec.get("materials", [])][:4]
    os.makedirs(os.path.join(OUT, "gen"), exist_ok=True); page = browser.new_page()
    f1 = f"gen/{ident}_3_plan.jpg"; shoot(page, plan_html(spec, 0, 0), os.path.join(OUT, f1))
    f2 = f"gen/{ident}_2_board.jpg"; shoot(page, board_html(spec, open(os.path.join(OUT, f1), "rb").read(), mats, 0, 0), os.path.join(OUT, f2))
    files, pdf = [f2, f1], None
    try:
        from client_pdf import build_pdf
        pdf = f"gen/{ident}.pdf"; build_pdf(page, spec, OUT, files, [], mats, os.path.join(OUT, pdf))
    except Exception as ex: log("client pdf failed", repr(ex)); pdf = None
    page.close(); raw = f"https://raw.githubusercontent.com/{REPO}/media/"
    return {"id": ident, "format": "single", "plan_only": True, "client": True, "do_not_publish": True,
            "category": spec.get("category", "residential"), "slot": "client (لا يُنشر)", "title_ar": spec.get("title_ar"),
            "space_ar": spec.get("space_ar"), "style_ar": spec.get("style_ar"), "palette_ar": spec.get("palette_ar"),
            "room": spec.get("room"), "materials": mats, "qa": [], "accuracy_ok": None,
            "notes": "البداية السريعة: مخطط + لوحة مواد + PDF بلا صورة واقعية", "images": [raw + f for f in files], "views": [],
            "pdf": (raw + pdf) if pdf else None, "created_riyadh": dt.datetime.now(RIY).strftime("%Y-%m-%d %H:%M")}

def build(spec, browser, ident, slot=None):
    if spec.get("plan_only") and is_client(spec, ident):
        return build_client_plan_only(spec, browser, ident)
    if spec.get("format") == "single" or ("materials" in spec and "slides" not in spec):
        return build_single(spec, browser, ident, slot)
    return build_multi(spec, browser, ident, slot)

def norm_slot(v):
    """Google Sheets turns "2026-11-07 00:00" into a date and exports it as "2026-11-07 0:00" — normalise to YYYY-MM-DD HH:MM."""
    v = (v or "").strip()
    for f in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M", "%m/%d/%Y %H:%M:%S", "%m/%d/%Y %H:%M"):
        try: return dt.datetime.strptime(v, f).strftime("%Y-%m-%d %H:%M")
        except ValueError: pass
    return v

def main():
    from playwright.sync_api import sync_playwright
    man_path = os.path.join(OUT, "manifest.json")
    manifest = json.load(open(man_path, encoding="utf-8")) if os.path.exists(man_path) else []
    done = {m["id"] for m in manifest}
    jobs = []
    for p in sorted(glob.glob(os.path.join(SPEC_DIR, "*.json"))):
        sp = json.load(open(p, encoding="utf-8")); ident = sp.get("id") or os.path.splitext(os.path.basename(p))[0]
        if ident not in done: jobs.append((sp, ident, sp.get("slot")))
    # backfill stories + reel for upcoming slot entries made before this feature (reuses their images)
    now0 = dt.datetime.now(RIY).replace(tzinfo=None); changed = False
    for m in manifest:
        try: st = dt.datetime.strptime(m.get("slot", ""), "%Y-%m-%d %H:%M")
        except Exception: continue
        if st > now0 and ("stories" not in m or not m.get("reel")):
            files = [u.split("/media/", 1)[1] for u in m.get("images", [])]
            if files and all(os.path.exists(os.path.join(OUT, f)) for f in files):
                try:
                    stories, reel = make_vertical(m["id"], files); raw = f"https://raw.githubusercontent.com/{REPO}/media/"
                    m["stories"] = [raw + f for f in stories]; m["reel"] = (raw + reel) if reel else None; changed = True
                    log("backfilled vertical", m["id"])
                except Exception as ex: log("backfill failed", m.get("id"), ex)
    if changed: json.dump(manifest, open(man_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    redo = [m for m in manifest if m.get("rebuild_reel") and m.get("format") == "single" and not m.get("client")]
    if redo:  # incident 28 (CEO 15-12): re-render the reel of flagged entries from their own images, no fal call
        with sync_playwright() as p:
            br = p.chromium.launch()
            for m in redo:
                try:
                    files = [u.split("/media/", 1)[1] for u in m["images"]]; pg = br.new_page()
                    _, reel, rsec, _ = single_reel(pg, m["id"], files, m.get("reel_hook_ar")); pg.close()
                    if reel: m["reel"] = f"https://raw.githubusercontent.com/{REPO}/media/" + reel; m["reel_frame_sec"] = rsec; m.pop("rebuild_reel"); m["reel_rebuilt"] = dt.datetime.now(RIY).strftime("%Y-%m-%d %H:%M")
                    log("reel rebuilt" if reel else "reel rebuild failed", m["id"])
                except Exception as ex: log("reel rebuild failed", m.get("id"), repr(ex))
            br.close()
        json.dump(manifest, open(man_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    if not jobs:  # buffer: build up to MAX_SETS upcoming slots (next 40h) that have a spec and no design yet
        now = dt.datetime.now(RIY).replace(tzinfo=None); max_sets = int(os.environ.get("MAX_SETS", "3"))
        done_slots = {m.get("slot") for m in manifest if not m.get("plan_only")}
        try:
            r = requests.get(PLAN_CSV, timeout=30); r.encoding = "utf-8"
            plan = {}
            for row in csv.DictReader(io.StringIO(r.text)):
                if not (row.get("spec_json") or "").strip(): continue
                k = norm_slot(row.get("slot"))
                if k: plan[k] = row
            log("plan", r.status_code, len(plan), "rows", (sorted(plan)[-1] if plan else repr(r.text[:120])))
        except Exception as ex:
            log("plan read failed", ex); plan = {}
        for key in sorted(plan):  # flexible publishing times chosen by the design/market agents
            try: slot = dt.datetime.strptime(key, "%Y-%m-%d %H:%M")
            except ValueError: log("bad slot", key); continue
            if not (dt.timedelta(minutes=20) <= slot - now <= dt.timedelta(hours=40)) or key in done_slots:
                if slot > now: log("skip", key, "in", slot - now, "done" if key in done_slots else "")
                continue
            try: sp = json.loads(plan[key]["spec_json"])
            except Exception as ex: log("bad spec", key, ex); continue
            ident = slot.strftime("%Y-%m-%d_%H%M") + "_" + re.sub(r"[^a-z0-9]+", "-", sp.get("space_en", "design").lower())[:20]
            jobs.append((sp, ident, key))
            if len(jobs) >= max_sets: break
        if not jobs: log("buffer full or no specs"); return
    with sync_playwright() as p:
        br = p.chromium.launch()
        for sp, ident, slot in jobs:
            try:
                m = build(sp, br, ident, slot)
                if not m and BLOCK and slot and not is_client(sp, ident) and not any(x.get("plan_only") and x.get("slot") == slot for x in manifest):
                    m = build_plan_only(sp, br, ident + "_plan", slot)  # E-47
                if m: manifest.append(m); log("OK", ident, len(m["images"]), "images", "plan_only" if m.get("plan_only") else "")
            except Exception as ex:
                log("build error", ident, repr(ex))
            json.dump(manifest[-300:], open(man_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        br.close()
    # prune images older than 7 days (Metricool keeps its own copy once scheduled)
    cut = dt.datetime.now(RIY).replace(tzinfo=None) - dt.timedelta(days=7)
    for m in manifest:
        try:
            c = dt.datetime.strptime(m["created_riyadh"], "%Y-%m-%d %H:%M")
            if c < cut and not m.get("pruned") and not str(m.get("id", "")).startswith("client-"):  # client deliveries are kept
                for u in m["images"]:
                    f = os.path.join(OUT, u.split("/media/", 1)[1])
                    if os.path.exists(f): os.remove(f)
                m["pruned"] = True
        except Exception: pass
    json.dump(manifest[-300:], open(man_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

try:
    main()
finally:
    with open(os.path.join(OUT, "log.txt"), "w", encoding="utf-8") as f:
        f.write(dt.datetime.now(RIY).isoformat() + "\n" + "\n".join(LOG) + "\n")
    # status.json on the media branch: read by the publishing/control agents (incident 14: fal balance hidden behind "success")
    st = {"checked_riyadh": dt.datetime.now(RIY).strftime("%Y-%m-%d %H:%M"), "fal": "blocked" if BLOCK else "ok",
          "detail": BLOCK[0] if BLOCK else "", "failed": FAILED,
          "vision": "dead" if len(DEAD_V) >= len(VISION) else "ok"}
    json.dump(st, open(os.path.join(OUT, "status.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
if BLOCK:
    print("::error::fal account blocked (balance) - no designs generated"); sys.exit(1)
