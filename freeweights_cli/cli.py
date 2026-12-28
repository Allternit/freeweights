#!/usr/bin/env python3
"""Freeweights day-one downloader and verifier (stdlib only).

  fw.py get <model-id | manifest-url-or-path> [--dir D] [--pubkey spec/keys/freeweights-v0.pub] [--no-verify-sig]
  fw.py verify <dir> <model-id | manifest> [--pubkey ...] [--no-verify-sig]
  fw.py info <model-id | manifest-path> [--remote] [--width N]
  fw.py search <words...> [--remote] [--width N] [--limit N]
  fw.py run <model-id> [--remote] [--overlay cloud.json]
  fw.py login | whoami | repo create <handle>/<name> [--type model|dataset] | repo status [repo] | upload <dir> <handle>/<name>

Verifies the minisign signature of the manifest (needs the minisign binary), then downloads
every file from the sources in priority order with resume, and checks size and sha256.
info and search print a model's card in the terminal: a dot-letter family monogram, the
newsgroup header lines (the RECORD face), key facts and the get/verify commands (the ACTION
face). Link-only models print the license link instead of commands."""
from http.client import HTTPException
import argparse, base64, contextlib, hashlib, json, os, re, shutil, subprocess, sys, tempfile, textwrap, unicodedata, urllib.error, urllib.parse, urllib.request
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOCAL = os.path.isdir(os.path.join(ROOT, "catalog"))  # true in a repository checkout, false when pip/brew installed
DEFAULT_PUB = next((p for p in (os.path.join(ROOT, "spec", "keys", "freeweights-v0.pub"), os.path.join(os.path.dirname(os.path.abspath(__file__)), "keys", "freeweights-v0.pub")) if os.path.exists(p)), "freeweights-v0.pub")
UA = {"User-Agent": "freeweights-fw/0.1"}
ORIGIN = os.environ.get("FREEWEIGHTS_URL", "https://freeweights.allternit.com").rstrip("/")
# Extra Hugging Face-compatible hubs (self-hosted mirrors) tried before the manifest's own sources.
# Bytes from a mirror are trusted only after they match the signed manifest's sha256, like any source.
MIRRORS = [u.strip().rstrip("/") for u in os.environ.get("FREEWEIGHTS_MIRROR", "").split(",") if u.strip()]
KEY_ID = "2DC28CC7B26A283B"

def fetch_bytes(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r: return r.read()

def load_manifest(src, workdir, pubkey, no_verify):
    """Returns (manifest dict, manifest path on disk, signature verdict string)."""
    src = resolve_manifest(src)
    if src.startswith(("http://", "https://")):
        path = os.path.join(workdir, os.path.basename(urllib.parse.urlparse(src).path))
        open(path, "wb").write(fetch_bytes(src))
        try: open(path + ".minisig", "wb").write(fetch_bytes(src + ".minisig"))
        except urllib.error.URLError: pass
    else: path = src
    raw = open(path, "rb").read()
    m = json.loads(raw)
    if raw.decode("utf-8") != json.dumps(m, sort_keys=True, indent=2, ensure_ascii=False) + "\n":
        sys.exit("REJECT: manifest bytes are not canonical JSON")
    if no_verify:
        print("WARNING: signature check skipped (--no-verify-sig); the manifest is NOT authenticated"); return m, path, "skipped"
    if not shutil.which("minisign"):
        sys.exit("minisign not found. Install it (brew install minisign) or pass --no-verify-sig to skip authentication.")
    if not os.path.exists(path + ".minisig"): sys.exit("REJECT: no .minisig next to the manifest")
    r = subprocess.run(["minisign", "-V", "-m", path, "-x", path + ".minisig", "-p", pubkey], capture_output=True, text=True)
    if r.returncode: sys.exit("REJECT: manifest signature failed: " + (r.stderr or r.stdout).strip())
    print("manifest signature: OK"); return m, path, "ok"

def resolve_manifest(src):
    """A model id (org/name) means its manifest: the local copy in manifests/ when this is a
    checkout of the repository, otherwise the one on the Freeweights site."""
    if src.startswith(("http://", "https://")) or os.path.exists(src) or src.count("/") != 1 or src.endswith(".json"):
        return src
    local = os.path.join(ROOT, "manifests", src.replace("/", "__") + ".json")
    return local if os.path.exists(local) else f"{ORIGIN}/manifests/{src}.json"

def sha_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while c := f.read(1 << 20): h.update(c)
    return h.hexdigest()

def file_ok(path, f): return os.path.isfile(path) and os.path.getsize(path) == f["size"] and sha_of(path) == f["sha256"]

def download(url, part, size):
    have = os.path.getsize(part) if os.path.exists(part) else 0
    if have > size: os.remove(part); have = 0
    if size == 0:
        with open(part, "wb"):
            pass
        return
    if have == size: return
    hdr = dict(UA)
    if have: hdr["Range"] = f"bytes={have}-"
    with urllib.request.urlopen(urllib.request.Request(url, headers=hdr), timeout=60) as r:
        if r.status == 206:
            expected = f"bytes {have}-{size-1}/{size}"
            if r.headers.get("Content-Range") != expected:
                raise OSError("source returned an unexpected byte range")
        elif r.status == 200:
            have = 0
        else:
            raise OSError("unexpected source response")
        length = r.headers.get("Content-Length")
        if length is not None and (not length.isdecimal() or int(length) != size - have):
            raise OSError("source size disagrees with manifest")
        with open(part, "ab" if have else "wb") as out:
            done = have
            while c := r.read(1 << 20):
                if done + len(c) > size:
                    raise OSError("source exceeded the signed size")
                out.write(c); done += len(c)
                print(f"\r  {done * 100 // max(size, 1):3d}% {done}/{size}", end="", flush=True)
            if done != size:
                raise OSError("source stopped early, preserving partial file")
    print()


def check_mirror(m, base, path):
    """Probe one pinned file without sending credentials, following redirects or reading weights."""
    parsed = urllib.parse.urlsplit(base)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or parsed.query or parsed.fragment or "\\" in base or any(c.isspace() for c in base)):
        raise ValueError("use an HTTPS hub URL without credentials, query or fragment")
    matches = [entry for entry in m["files"] if entry["path"] == path]
    if len(matches) != 1 or any(x in ("", ".", "..") for x in path.split("/")):
        raise ValueError("expected one exact path in the signed manifest")
    entry = matches[0]
    prefix = "datasets/" if m["section"] == "alt.freeweights.datasets" else ""
    sha = m["upstream"]["commit"]
    target = f"{base.rstrip('/')}/{prefix}{m['id']}/resolve/{sha}/{urllib.parse.quote(path)}"
    req = urllib.request.Request(target, headers=UA, method="HEAD")
    # A redirect can become a GET in urllib. Require a direct Hub response.
    class Direct(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None
    opener = urllib.request.build_opener(Direct())
    with opener.open(req, timeout=20) as response:
        h = response.headers
        size = h.get("x-linked-size", h.get("content-length"))
        etag = h.get("x-linked-etag", h.get("etag", "")).strip('"')
        if (response.status != 200 or h.get("x-repo-commit") != sha
                or size != str(entry["size"]) or etag != entry["sha256"]):
            raise ValueError("hub metadata does not match the signed commit, size and SHA-256")
    return dict(host=parsed.hostname, id=m["id"], commit=sha, path=path, size=entry["size"],
                sha256=entry["sha256"], verification="metadata only")


def sources_of(m):
    own = sorted((s for s in m["sources"] if s.get("url")), key=lambda s: (s["priority"], s["url"]))
    commit = (m.get("upstream") or {}).get("commit")
    extra = []
    prefix = "datasets/" if m.get("section") == "alt.freeweights.datasets" else ""
    for base in MIRRORS:
        # A mirror may not keep the publisher's commit ids (re-uploads make new ones), so try the pinned
        # commit first and then main; the sha256 check decides either way.
        for rev in ([commit] if commit else []) + ["main"]:
            extra.append({"type": "mirror", "priority": -1, "url": f"{base}/{prefix}{m['id']}/resolve/{rev}/"})
    return extra + own

def cmd_get(a):
    work = tempfile.mkdtemp(prefix="fw-")
    m, mpath, sig = load_manifest(a.manifest, work, a.pubkey, a.no_verify_sig)
    dest = a.dir or m["id"].replace("/", "__")
    os.makedirs(dest, exist_ok=True)
    shutil.copy(mpath, os.path.join(dest, "freeweights-manifest.json"))
    if os.path.exists(mpath + ".minisig"): shutil.copy(mpath + ".minisig", os.path.join(dest, "freeweights-manifest.json.minisig"))
    srcs = sources_of(m)
    if not srcs: sys.exit("no downloadable source (magnet-only manifests need a torrent client)")
    print(f"{m['id']} @ {m['upstream']['commit'][:12]}  license {m['license']['id']}  {len(m['files'])} files")
    for f in m["files"]:
        target = os.path.join(dest, f["path"])
        os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
        if file_ok(target, f): print(f"have {f['path']}"); continue
        print(f"get  {f['path']} ({f['size']} bytes)")
        for s in srcs:
            url = s["url"] + urllib.parse.quote(f["path"])
            part = target + ".part"
            try: download(url, part, f["size"])
            except (urllib.error.URLError, OSError, HTTPException) as e:
                print(f"  source failed ({e}); next")
                continue
            if file_ok(part, f):
                os.replace(part, target)
                if s.get("type") == "mirror": print(f"  from mirror {urllib.parse.urlsplit(url).netloc}")
                break
            print("  hash/size mismatch; discarding, next source"); os.remove(part)
    return cmd_verify_dir(dest, m, sig)

def cmd_verify_dir(dest, m, sig="ok"):
    bad = []
    for f in m["files"]:
        p = os.path.join(dest, f["path"])
        if not os.path.isfile(p): bad.append((f["path"], "missing"))
        elif os.path.getsize(p) != f["size"]: bad.append((f["path"], "size"))
        elif sha_of(p) != f["sha256"]: bad.append((f["path"], "sha256"))
    for p, why in bad: print(f"FAIL {p}: {why}")
    ok = not bad
    print(f"VERDICT: {'PASS' if ok else 'FAIL'}  {len(m['files']) - len(bad)}/{len(m['files'])} files verified, signature {sig}, {m['id']}")
    return 0 if ok else 1

def cmd_verify(a):
    work = tempfile.mkdtemp(prefix="fw-")
    m, _, sig = load_manifest(a.manifest, work, a.pubkey, a.no_verify_sig)
    return cmd_verify_dir(a.dir, m, sig)


# ---------- info / search: the model card in the terminal ----------
# Same dot lettering as the site (5-row glyphs), drawn with braille characters.
FONT = {
    "A": ["..#..", ".#.#.", "#####", "#...#", "#...#"], "B": ["####.", "#...#", "####.", "#...#", "####."],
    "C": [".####", "#....", "#....", "#....", ".####"], "D": ["####.", "#...#", "#...#", "#...#", "####."],
    "E": ["#####", "#....", "####.", "#....", "#####"], "F": ["#####", "#....", "####.", "#....", "#...."],
    "G": [".####", "#....", "#.###", "#...#", ".###."], "H": ["#...#", "#...#", "#####", "#...#", "#...#"],
    "I": ["###", ".#.", ".#.", ".#.", "###"], "J": ["..###", "...#.", "...#.", "#..#.", ".##.."],
    "K": ["#...#", "#..#.", "###..", "#..#.", "#...#"], "L": ["#....", "#....", "#....", "#....", "#####"],
    "M": ["#...#", "##.##", "#.#.#", "#...#", "#...#"], "N": ["#...#", "##..#", "#.#.#", "#..##", "#...#"],
    "O": [".###.", "#...#", "#...#", "#...#", ".###."], "P": ["####.", "#...#", "####.", "#....", "#...."],
    "Q": [".###.", "#...#", "#.#.#", "#..#.", ".##.#"], "R": ["####.", "#...#", "####.", "#.#..", "#..##"],
    "S": [".####", "#....", ".###.", "....#", "####."], "T": ["#####", "..#..", "..#..", "..#..", "..#.."],
    "U": ["#...#", "#...#", "#...#", "#...#", ".###."], "V": ["#...#", "#...#", "#...#", ".#.#.", "..#.."],
    "W": ["#...#", "#...#", "#.#.#", "##.##", "#...#"], "X": ["#...#", ".#.#.", "..#..", ".#.#.", "#...#"],
    "Y": ["#...#", ".#.#.", "..#..", "..#..", "..#.."], "Z": ["#####", "...#.", "..#..", ".#...", "#####"],
    "0": [".###.", "#..##", "#.#.#", "##..#", ".###."], "1": [".#.", "##.", ".#.", ".#.", "###"],
    "2": ["####.", "....#", ".###.", "#....", "#####"], "3": ["####.", "....#", ".###.", "....#", "####."],
    "4": ["#..#.", "#..#.", "#####", "...#.", "...#."], "5": ["#####", "#....", "####.", "....#", "####."],
    "6": [".###.", "#....", "####.", "#...#", ".###."], "7": ["#####", "....#", "...#.", "..#..", "..#.."],
    "8": [".###.", "#...#", ".###.", "#...#", ".###."], "9": [".###.", "#...#", ".####", "....#", ".###."],
}
# Same family codes as the site (site/build.mjs MONO).
MONO = {"qwen": "QW", "deepseek": "DS", "kimi": "KM", "glm": "GL", "minimax": "MX", "mimo": "MO", "gemma": "GM", "gpt-oss": "GO",
        "olmo": "OL", "nemotron": "NV", "phi": "PH", "mistral": "MS", "speech": "SP", "embed": "EM", "image": "IM", "ocr": "OC",
        "datasets": "DT", "tools": "TL", "abliterated": "AB", "video": "VI", "music": "MU", "allternit": "AT"}
LC = {"permissive": "permissive", "custom": "custom terms", "non-commercial": "non-commercial", "gated": "gated"}
BRAILLE = [(0, 0, 0x01), (0, 1, 0x02), (0, 2, 0x04), (1, 0, 0x08), (1, 1, 0x10), (1, 2, 0x20), (0, 3, 0x40), (1, 3, 0x80)]

def monogram(code, big=False):
    """Two-letter code -> dot lettering. big: 5 lines, one braille block per glyph dot (the card).
    Otherwise 3 lines, each glyph dot a 2x2 group of braille dots (search results)."""
    rows = [""] * 5
    for i, ch in enumerate(code.upper()[:2]):
        g = FONT.get(ch, ["...", "...", "...", "...", "..."])
        for r in range(5): rows[r] += ("." if i else "") + g[r]
    if big: return ["".join("\u28ff" if c == "#" else "\u2800" for c in line) for line in rows]
    w = len(rows[0]); dots = [[False] * (w * 2) for _ in range(12)]
    for r in range(5):
        for c in range(w):
            if rows[r][c] == "#":
                for dy in (0, 1):
                    for dx in (0, 1): dots[r * 2 + dy][c * 2 + dx] = True
    out = []
    for cr in range(3):
        line = ""
        for cc in range(w):
            v = 0
            for dx, dy, bit in BRAILLE:
                y, x = cr * 4 + dy, cc * 2 + dx
                if y < 12 and dots[y][x]: v |= bit
            line += chr(0x2800 + v)
        out.append(line)
    return out

def human(n):
    if n is None: return "size unknown"
    u, i, v = ["B", "KB", "MB", "GB", "TB"], 0, float(n)
    while v >= 1000 and i < len(u) - 1: v /= 1000; i += 1
    return (f"{round(v):,}" if v >= 100 or i == 0 else f"{v:.1f}" if v >= 10 else f"{v:.2f}") + " " + u[i]

def params_str(n):
    if not n: return ""
    return f"{n / 1e12:.2f}".rstrip("0").rstrip(".") + "T" if n >= 1e12 else f"{n / 1e9:.1f}".rstrip("0").rstrip(".") + "B" if n >= 1e9 else f"{round(n / 1e6)}M"

def catalog_rows(remote):
    if remote:
        data = json.loads(fetch_bytes(f"{ORIGIN}/api/catalog"))
    else:
        data = json.load(open(os.path.join(ROOT, "catalog", "catalog.json")))
    rows = data if isinstance(data, list) else data.get("models") or data.get("rows") or []
    seen = {r["id"]: r for r in rows if isinstance(r, dict) and r.get("id")}
    if not remote:
        rdir = os.path.join(ROOT, "catalog", "rows")
        for f in sorted(os.listdir(rdir)) if os.path.isdir(rdir) else []:
            if f.endswith(".json"):
                try: r = json.load(open(os.path.join(rdir, f)))
                except ValueError: continue
                if isinstance(r, dict) and r.get("id"): seen.setdefault(r["id"], r)
    return list(seen.values())

def manifest_for(row, remote):
    """(manifest or None, sha256 of its bytes, signed?) for a catalog row."""
    rid = row["id"]
    if remote:
        url = row.get("manifest_url")
        if not url: return None, "", False
        try: raw = fetch_bytes(url)
        except (urllib.error.URLError, OSError): return None, "", False
        try: fetch_bytes(url + ".minisig"); signed = True
        except (urllib.error.URLError, OSError): signed = False
        return json.loads(raw), hashlib.sha256(raw).hexdigest(), signed
    path = os.path.join(ROOT, "manifests", rid.replace("/", "__") + ".json")
    if not os.path.exists(path): return None, "", False
    raw = open(path, "rb").read()
    return json.loads(raw), hashlib.sha256(raw).hexdigest(), os.path.exists(path + ".minisig")

def card_data(row, remote, fetch=True):
    m, sha, signed = manifest_for(row, remote) if fetch else (None, "", False)
    lc = row.get("license_class")
    link_only = lc in ("non-commercial", "gated", "territory", "unreviewed") or not row.get("manifest_url")
    fam = row["section"].replace("alt.freeweights.", "")  # the site's monogram follows the section
    files = (m or {}).get("files") or []
    tasks = row.get("tasks") or []
    size = row.get("total_size") if row.get("total_size") is not None else (sum(f.get("size", 0) for f in files) if files else None)
    up = (m or {}).get("upstream") or {}
    host = up.get("host") or urllib.parse.urlparse(row.get("upstream_url") or "").netloc or "huggingface.co"
    what = "Dataset" if row["section"] == "alt.freeweights.datasets" else (tasks[0].replace("-", " ").capitalize() + " model") if tasks else "Model"
    p = params_str(row.get("params"))
    fmts = row.get("formats") or []
    summary = row.get("summary") or f"{what}{' with ' + p + ' parameters' if p else ''}. {(' and '.join(fmts) or 'files').capitalize()}, {human(size)} in all. Published by {row['id'].split('/')[0]} under {row.get('license_id') or 'see card'}."
    return {"id": row["id"], "name": row.get("display_name") or row["id"].split("/")[-1], "org": row["id"].split("/")[0], "section": row["section"],
            "mono": MONO.get(fam) or "".join(c for c in fam if c.isalnum())[:2].upper() or "FW", "added": str(row.get("added_at") or "")[:10],
            "commit": (up.get("commit") or "")[:7], "signed": signed and not link_only, "sha": sha[:12], "files": len(files), "size": size, "params": p,
            "formats": fmts, "task": tasks[0].replace("-", " ") if tasks else "", "license": row.get("license_id") or "see card", "lc": lc or "",
            "terms": bool(row.get("requires_terms")), "link_only": link_only, "host": host, "summary": summary,
            "license_url": row.get("license_url") or row.get("upstream_url") or f"https://{host}/{row['id']}"}

class Paint:
    def __init__(self, on): self.on = on
    def __call__(self, code, s): return f"\033[{code}m{s}\033[0m" if self.on and s else s

def cols(s):  # display width: braille and box drawing are one column; wide East Asian chars are two
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 0 if unicodedata.combining(c) else 1 for c in s)

def fit(s, w):
    if cols(s) <= w: return s + " " * (w - cols(s))
    out = ""
    for c in s:
        if cols(out + c) > w - 1: break
        out += c
    return out + "…" + " " * (w - 1 - cols(out))

def term_width(arg):
    if arg: return max(60, arg)
    return max(60, min(100, shutil.get_terminal_size((80, 24)).columns))

def render_card(d, width, paint):
    """The card as box-drawn lines: RECORD header with the monogram, summary, facts, ACTION."""
    inner = width - 4
    dim, bold, acc, ok, warn = (lambda s: paint("2", s)), (lambda s: paint("1", s)), (lambda s: paint("38;5;173", s)), (lambda s: paint("32", s)), (lambda s: paint("33", s))
    def row(text, painted=None):  # pad on the plain text, then paint
        f = fit(text, inner)
        if painted is None: return f"│ {f} │"
        return f"│ {painted(f.rstrip())}{' ' * (inner - cols(f.rstrip()))} │"
    title = f" {d['section']} "; tag = " link only " if d["link_only"] else " fw "
    top = "┌─" + title + "─" * max(1, width - 4 - cols(title) - cols(tag)) + tag + "─┐"
    sep = "├" + "─" * (width - 2) + "┤"
    out = [dim(top)]
    head = [("From:", f"{d['org']} <{d['host']}/{d['org']}>"), ("Newsgroups:", d["section"]), ("Subject:", d["name"]), ("Date:", d["added"] or "unknown")]
    if d["commit"]: head.append(("Commit:", d["commit"]))
    if d["signed"]: head.append(("Signed:", f"{KEY_ID} ✓"))
    mono = monogram(d["mono"], big=True); mw = cols(mono[0]) + 3
    while len(head) < len(mono): head.append(("", ""))
    for i, (k, v) in enumerate(head):
        left = mono[i] if i < len(mono) else ""
        plain = fit(left, mw) + f"{k:<12}" + v
        f = fit(plain, inner)
        lp, rest = f[:len(fit(left, mw))], f[len(fit(left, mw)):]
        key, val = rest[:12], rest[12:]
        val_p = bold(val.rstrip()) + val[len(val.rstrip()):] if k == "Subject:" else ok(val.rstrip()) + val[len(val.rstrip()):] if k == "Signed:" else val
        out.append(dim("│ ") + acc(lp) + dim(key) + val_p + dim(" │"))
    out.append(dim(sep))
    for line in textwrap.wrap(d["summary"], inner) or [""]:
        out.append(dim("│ ") + fit(line, inner) + dim(" │"))
    out.append(dim(sep))
    facts = [f"params {d['params'] or 'not stated'}", f"size {human(d['size'])}", " ".join(d["formats"]) or "files", f"{d['license']} ({LC.get(d['lc'], d['lc'] or 'see card')})"]
    if d["task"]: facts.insert(3, d["task"])
    for line in textwrap.wrap("  ·  ".join(facts), inner):
        out.append(dim("│ ") + fit(line, inner) + dim(" │"))
    out.append(dim(sep))
    if d["link_only"]:
        out.append(dim("│ ") + warn(fit("link only — read the license:", inner)) + dim(" │"))
        for line in textwrap.wrap(d["license_url"], inner, break_long_words=True, break_on_hyphens=False):
            out.append(dim("│ ") + fit(line, inner) + dim(" │"))
    else:
        if d["terms"]: out.append(dim("│ ") + warn(fit("# custom terms: read the license before you download", inner)) + dim(" │"))
        repo = d["id"].split("/", 1)[1]
        cmds = [("$ ", f"fw get {d['id']}"), ("# ", f"manifest sha256 {d['sha'] or 'pending'}… · {d['files']} files"), ("$ ", f"fw verify ./{repo} {d['id']}")]
        for pre, c in cmds:
            if pre == "# ":
                out.append(dim("│ ") + dim(fit(pre + c, inner)) + dim(" │")); continue
            # commands wrap instead of being cut, so they stay copyable
            for j, part in enumerate(textwrap.wrap(c, inner - 2, break_long_words=True, break_on_hyphens=False)):
                out.append(dim("│ ") + (acc("$ ") if j == 0 else "  ") + fit(part, inner - 2) + dim(" │"))
    out.append(dim("└" + "─" * (width - 2) + "┘"))
    return out

def find_row(rows, key):
    if os.path.isfile(key):  # a manifest path
        m = json.load(open(key)); key = m.get("id", key)
    k = key.lower()
    for r in rows:
        if r["id"].lower() == k: return r
    hits = [r for r in rows if r["id"].lower().endswith("/" + k) or (r.get("display_name") or "").lower() == k]
    return hits[0] if len(hits) == 1 else None

def color_on():
    return sys.stdout.isatty() and not os.environ.get("NO_COLOR")

def cmd_info(a):
    a.remote = a.remote or not LOCAL
    rows = catalog_rows(a.remote)
    r = find_row(rows, a.model)
    if not r:
        print(f"no model {a.model} in the catalog. Try: fw search {a.model.split('/')[-1]}", file=sys.stderr); return 1
    print("\n".join(render_card(card_data(r, a.remote), term_width(a.width), Paint(color_on()))))
    return 0

CLOUD_API = "https://api.allternit.com/v1"
CHAT_URL = "https://ai.allternit.com/?model="

def cloud_for(row, remote, overlay=None):
    """The Allternit Cloud entry for a catalog row (dict with `model`) or None. Reads an overlay file
    (--overlay, or catalog/overlay/cloud.json in a checkout); when installed it asks the hub API."""
    path = overlay or (None if remote or not LOCAL else os.path.join(ROOT, "catalog", "overlay", "cloud.json"))
    if path:
        try:
            with open(path, encoding="utf-8") as f: return json.load(f).get(row["id"])
        except (OSError, ValueError): return None
    try: return api_get(f"/api/models/{row['id']}").get("allternit")
    except (urllib.error.URLError, OSError, ValueError): return None

def run_lines(row, cloud):
    rid = row["id"]
    if cloud:
        via = " (the model this build was made from)" if cloud.get("via_parent") else ""
        return [f"{rid} is on Allternit Cloud as {cloud['model']}{via}.", "",
                f"curl {CLOUD_API}/chat/completions \\",
                '  -H "Authorization: Bearer $ALLTERNIT_API_KEY" \\',
                '  -H "Content-Type: application/json" \\',
                f"""  -d '{{"model": "{cloud['model']}", "messages": [{{"role": "user", "content": "Hello"}}]}}'""", "",
                f"Chat with it: {CHAT_URL}{urllib.parse.quote(cloud['model'])}"]
    out = [f"{rid} is not on Allternit Cloud. To run it on this machine:", ""]
    if "gguf" in (row.get("formats") or []):
        out += [f"HF_ENDPOINT={ORIGIN} hf download {rid} --include '*Q4_K_M*' --local-dir ./{rid.split('/')[-1]}", f"llama-server -m ./{rid.split('/')[-1]}/<file>.gguf"]
    elif "mlx" in (row.get("formats") or []):
        out += [f"HF_ENDPOINT={ORIGIN} mlx_lm.generate --model {rid} --prompt 'Hello'"]
    elif "text-generation" in (row.get("tasks") or []) or "image-text-to-text" in (row.get("tasks") or []):
        out += [f"HF_ENDPOINT={ORIGIN} vllm serve {rid}"]
    else:
        out += [f"python3 fw.py get {rid} --dir ./{rid.split('/')[-1]}"]
    return out

def cmd_run(a):
    a.remote = a.remote or not LOCAL
    r = find_row(catalog_rows(a.remote), a.model)
    if not r:
        print(f"no model {a.model} in the catalog. Try: fw search {a.model.split('/')[-1]}", file=sys.stderr); return 1
    print("\n".join(run_lines(r, cloud_for(r, a.remote, a.overlay))))
    return 0

TIER_RANK = {"T0": 0, "T1": 1, "T2": 2}
REL_RANK = {"base": 0, "finetune": 1, "merge": 1, "quant": 2, "adapter": 2}
def rank_of(r):
    """Same order as the site and the API: official lab repos and base models first, then
    fine-tunes, then quants and adapters. Order is never for sale."""
    rel = (r.get("relation") or {}).get("type") or "base"
    t = TIER_RANK.get(r.get("tier") or "")
    if t is None:
        norm = lambda x: re.sub(r"[^a-z0-9]", "", str(x or "").lower())
        o, f = norm(r["id"].split("/")[0]), norm(r.get("family"))
        t = 0.5 if rel == "base" and f and o and (f in o or o in f) else 2.5 if rel == "base" else 3
    return round(t * 10) + REL_RANK.get(rel, 1)

def api_get(path):
    return json.loads(fetch_bytes(ORIGIN + path))

def api_search(words, limit=1000):
    """Ask the live hub API (GET /api/models?search=) for models matching every word. The API
    matches one text needle on id and display name, so send the longest word and keep the
    models whose id, name, task, format, section or license contain all words."""
    needle = max(words, key=len)
    hits = api_get("/api/models?" + urllib.parse.urlencode({"search": needle, "limit": limit, "sort": "rank"}))
    def text(h): return " ".join([h.get("id", ""), h.get("pipeline_tag") or "", h.get("library_name") or "", h.get("section") or "", h.get("license") or ""]).lower()
    ids = [h["id"] for h in hits if all(w in text(h) for w in words)]
    if not ids: return []
    rows = {r["id"]: r for r in catalog_rows(True)}  # one request; the cards need the catalog fields
    return [rows[i] for i in ids if i in rows]

def cmd_search(a):
    words = [w.lower() for w in a.words]
    if a.local:
        if not LOCAL: print("fw search --local needs a repository checkout.", file=sys.stderr); return 2
        rows = catalog_rows(False)
        def text(r): return " ".join([r["id"], r.get("display_name") or "", r["section"], " ".join(r.get("tasks") or []), " ".join(r.get("formats") or []), r.get("license_id") or "", r.get("license_class") or ""]).lower()
        hits = sorted((r for r in rows if all(w in text(r) for w in words)), key=lambda r: str(r.get("added_at") or ""), reverse=True)
        hits.sort(key=rank_of)  # stable: rank first, newest first within a rank
    else:
        try: hits = api_search(words)
        except (urllib.error.URLError, OSError, ValueError) as e:
            print(f"fw search: cannot reach {ORIGIN} ({getattr(e, 'reason', e)}). Check your connection and try again.", file=sys.stderr); return 2
    a.remote = not a.local
    width, paint = term_width(a.width), Paint(color_on())
    q = " ".join(a.words)
    if not hits:
        print(f'no model matches "{q}"'); return 1
    print(paint("2", f'fw search: {len(hits)} match{"es" if len(hits) != 1 else ""} for "{q}"'))
    if len(hits) <= a.cards:
        for r in hits: print("\n".join(render_card(card_data(r, a.remote), width, paint)))
        return 0
    for r in hits[: a.limit]:
        d = card_data(r, a.remote, fetch=False)
        mono = monogram(d["mono"])
        facts = f"{human(d['size'])} · {LC.get(d['lc'], d['lc'] or 'see card')}"
        line1 = fit(f"{d['name']}", width - 16 - cols(facts)) + "  " + facts
        line2 = fit(f"From: {d['org']}  in {d['section']}  {d['added']}", width - 14)
        cmd = "link only — read the license: " + d["license_url"] if d["link_only"] else f"$ fw get {d['id']}"
        print(paint("38;5;173", mono[0]) + "  " + paint("1", line1))
        print(paint("38;5;173", mono[1]) + "  " + paint("2", line2))
        parts = textwrap.wrap(cmd, width - 13, break_long_words=True, break_on_hyphens=False)
        print(paint("38;5;173", mono[2]) + "  " + (paint("33", parts[0]) if d["link_only"] else parts[0]))
        for part in parts[1:]: print(" " * 13 + (paint("33", part) if d["link_only"] else part))
    more = len(hits) - a.limit
    print(paint("2", (f"{more} more. " if more > 0 else "") + "fw info <id> shows the full card."))
    return 0

# ---- uploads: login, whoami, repo create, upload, repo status (stdlib only) -------------------------
TOKEN_PATH = os.environ.get("FW_TOKEN_FILE") or os.path.join(os.path.expanduser("~"), ".config", "freeweights", "token")
KEY_URL = "https://platform.allternit.com/api-keys?create=freeweights"
SKIP_NAMES = {".git", ".DS_Store", ".cache"}

def read_token():
    t = os.environ.get("FW_TOKEN", "").strip()
    if t: return t
    try:
        with open(TOKEN_PATH) as token_file:
            return token_file.read().strip()
    except OSError: return ""

def write_token(tok):
    os.makedirs(os.path.dirname(TOKEN_PATH) or ".", mode=0o700, exist_ok=True)
    fd, path = tempfile.mkstemp(dir=os.path.dirname(TOKEN_PATH) or ".", prefix=".token-")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(tok + "\n")
        os.replace(path, TOKEN_PATH)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(path)

class ApiError(Exception):
    def __init__(self, status, body, retry_after=None):
        self.status, self.body, self.retry_after = status, body, retry_after
        super().__init__(self.message())
    def message(self):
        b = self.body
        if isinstance(b, dict):
            err = b.get("error")
            msg = b.get("message") or (err.get("message") if isinstance(err, dict) else err) or ""
            code = b.get("code") or (err if isinstance(err, str) and b.get("message") else "")
            out = f"{msg} ({code})" if code and code != msg else str(msg)
            if b.get("paths"): out += " Refused paths: " + ", ".join(b["paths"]) + "."
        else: out = str(b)[:300]
        if self.retry_after: out += f" Try again in {self.retry_after} seconds."
        return f"HTTP {self.status}: {out or 'request refused'}"

def http(method, url, token=None, body=None, headers=None, ctype=None):
    h = {**UA, **(headers or {})}
    if ctype: h["Content-Type"] = ctype
    req = urllib.request.Request(url, data=body, headers=h, method=method)
    if token: req.add_unredirected_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=120) as r: return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        raw = e.read()
        try: parsed = json.loads(raw)
        except ValueError: parsed = raw.decode("utf-8", "replace")
        raise ApiError(e.code, parsed, e.headers.get("Retry-After"))

LFS = "application/vnd.git-lfs+json"
def call_json(method, path, token=None, obj=None, ctype="application/json", accept="application/json"):
    body = None if obj is None else json.dumps(obj).encode()
    _, _, raw = http(method, path if path.startswith("http") else ORIGIN + path, token, body, {"Accept": accept}, ctype if obj is not None else None)
    return json.loads(raw) if raw else {}

def need_token():
    t = read_token()
    if not t: sys.exit("not logged in. Run: fw login")
    return t

def split_repo(spec):
    if spec.count("/") != 1 or not all(spec.split("/")): sys.exit(f"repo must look like <handle>/<name>, got: {spec}")
    return spec.split("/")

def cmd_login(a):
    key = a.token or os.environ.get("FW_TOKEN", "")
    if not key:
        print(f"Make a key with the freeweights.write scope at {KEY_URL}\nthen paste it here (it starts with alt_).")
        import getpass
        key = getpass.getpass("key: ") if sys.stdin.isatty() else sys.stdin.readline()
    key = key.strip()
    if not key.startswith("alt_"): print("That does not look like an Allternit key (alt_...). Nothing saved.", file=sys.stderr); return 2
    try: who = call_json("GET", "/api/whoami-v2", key)
    except ApiError as e:
        print(f"fw login: the key was not accepted. {e}", file=sys.stderr); return 1
    if getattr(a, "require_write", False) and "freeweights.write" not in (who.get("allternit") or {}).get("scopes", []):
        print("This account key lacks freeweights.write. Nothing saved.", file=sys.stderr)
        return 1
    write_token(key)
    print(f"logged in as {who.get('name')}. Key saved to {TOKEN_PATH} (mode 600).")
    return 0

def cmd_whoami(a):
    try: who = call_json("GET", "/api/whoami-v2", need_token())
    except ApiError as e: print(f"fw whoami: {e}", file=sys.stderr); return 1
    print(who.get("name")); print(f"id: {who.get('id')}")
    if who.get("fullname"): print(f"name: {who['fullname']}")
    return 0

def cmd_repo_create(a):
    ns, name = split_repo(a.repo)
    hidden = getattr(a, "private", False)
    token = need_token()
    try:
        payload = {"name": name, "type": a.type, "organization": ns}
        if hidden:
            access = call_json("GET", "/api/fw/v1/account", token).get("storage_access") or {}
            if access.get("private_repos_enabled") is not True:
                print("Private creation is unavailable. No repository created.", file=sys.stderr)
                return 1
            payload["private"] = True
        r = call_json("POST", "/api/repos/create", token, payload)
    except ApiError as e:
        if e.status == 409 and not hidden and isinstance(e.body, dict) and (e.body.get("url") or e.body.get("error") == "exists"): print(f"{a.repo} already exists."); return 0
        print(f"fw repo create: {e}", file=sys.stderr); return 1
    if hidden:
        if r.get("private") is not True or not re.fullmatch(r"rp_[A-Za-z0-9]+", r.get("id") or ""):
            print("Server did not confirm private visibility. Stop and check the account.", file=sys.stderr)
            return 1
        print(f"created private repo {a.repo} ({r['id']})")
        return 0
    print(f"created {a.repo}: {r.get('url')}")
    return 0

def cmd_private_files(a):
    if not re.fullmatch("rp_[A-Za-z0-9]+", a.repo_id):
        print("expected a stable repository ID", file=sys.stderr)
        return 2
    if (a.path is None) != (a.output is None):
        print("supply both --path and --output for a download", file=sys.stderr)
        return 2
    route = "/api/fw/v1/repos/" + a.repo_id + "/files"
    token = need_token()
    try:
        head = call_json("GET", route, token)
        if head["id"] != a.repo_id or not re.fullmatch("[0-9a-f]{40}", head["commit"]):
            raise ValueError("unexpected repository or commit")
        if a.path is None:
            print(json.dumps(head, ensure_ascii=True))
            return 0
        files = [f for f in head["files"] if f["path"] == a.path]
        if len(files) != 1:
            raise ValueError("expected one matching file")
        entry = files[0]
        if not re.fullmatch("[0-9a-f]{64}", entry["sha256"]) or type(entry["size"]) is not int or entry["size"] < 0:
            raise ValueError("invalid file metadata")
        if os.path.lexists(a.output):
            raise ValueError("choose an unused output path")
        link = call_json("POST", route, token, {"commit": head["commit"], "path": a.path})
        if link["commit"] != head["commit"] or any(link[k] != entry[k] for k in ("path", "size", "sha256")):
            raise ValueError("file changed during download request")
        url = urllib.parse.urlsplit(link["href"])
        if (url.scheme != "https" or url.username is not None or not url.hostname
                or not url.hostname.endswith(".r2.cloudflarestorage.com")):
            raise ValueError("unexpected download origin")
        with tempfile.TemporaryDirectory(dir=os.path.dirname(os.path.abspath(a.output))) as tmp:
            part = os.path.join(tmp, "download")
            # The separate storage request gets only the time-limited URL.
            download(link["href"], part, entry["size"])
            if not file_ok(part, entry):
                raise ValueError("private file checksum failed")
            os.chmod(part, 0o600)
            os.link(part, a.output)
        print("private file size and SHA-256 verified")
        return 0
    except (ApiError, OSError, HTTPException, ValueError, KeyError, TypeError):
        # Never print exceptions containing a storage capability or private path.
        print("Private file unavailable. Check account access, scan status and output path.", file=sys.stderr)
        return 1


def list_files(root):
    out = []
    for d, dirs, files in os.walk(root):
        dirs[:] = sorted(x for x in dirs if x not in SKIP_NAMES)
        for f in sorted(files):
            full = os.path.join(d, f)
            if f not in SKIP_NAMES and os.path.isfile(full): out.append((os.path.relpath(full, root).replace(os.sep, "/"), full))
    return out

def put_part(url, path, offset, length):
    with open(path, "rb") as f:
        f.seek(offset); data = f.read(length)
    _, hdr, _ = http("PUT", url, None, data)
    return {k.lower(): v for k, v in hdr.items()}.get("etag", "").strip()

def upload_checkpoint(o, href, chunk):
    # Signed URLs change on retry. The reservation path persists until expiry.
    url = urllib.parse.urlsplit(href)
    origin = urllib.parse.urlsplit(ORIGIN)
    if (url.scheme, url.netloc) != (origin.scheme, origin.netloc):
        raise ValueError("unexpected upload completion origin")
    if not re.fullmatch(r"/api/fw/v1/lfs/up_[0-9A-Z]+/complete", url.path):
        raise ValueError("invalid upload reservation")
    identity = json.dumps([ORIGIN, url.path, o["oid"], o["size"], chunk], separators=(",", ":"))
    directory = os.path.join(os.path.dirname(os.path.abspath(TOKEN_PATH)), "upload-parts")
    os.makedirs(directory, mode=0o700, exist_ok=True)
    return os.path.join(directory, hashlib.sha256(identity.encode()).hexdigest() + ".json")


def save_parts(path, tags):
    with tempfile.NamedTemporaryFile(mode="w", dir=os.path.dirname(path), delete=False) as tmp:
        try:
            json.dump(tags, tmp)
            tmp.close()
            os.replace(tmp.name, path)
        finally:
            if os.path.exists(tmp.name):
                os.unlink(tmp.name)


def multipart(o, full, token, href, header):
    chunk = int(header["chunk_size"])
    if chunk <= 0 or o["size"] != os.path.getsize(full):
        raise ValueError("invalid part size or file changed")
    count = (o["size"] + chunk - 1) // chunk
    keys = sorted((k for k in header if k.isdigit()), key=int)
    if not count or len(keys) != count or any(int(k) != n for n, k in enumerate(keys, 1)):
        raise ValueError("incomplete multipart instructions")
    path = upload_checkpoint(o, href, chunk)
    try:
        with open(path) as source:
            tags = json.load(source)
    except (FileNotFoundError, ValueError):
        tags = {}
    if not isinstance(tags, dict):
        tags = {}
    parts = []
    for n, key in enumerate(keys, 1):
        tag = tags.get(str(n))
        if not isinstance(tag, str) or not tag.strip():
            tag = put_part(header[key], full, (n - 1) * chunk, chunk)
            if not tag:
                raise ValueError("storage returned no part ETag")
            tags[str(n)] = tag
            save_parts(path, tags)
        parts.append({"partNumber": n, "etag": tag})
    if sha_of(full) != o["oid"]:
        os.unlink(path)
        raise ValueError("file changed during upload")
    try:
        call_json("POST", href, token, {"oid": o["oid"], "parts": parts}, LFS, LFS)
    except ApiError as exc:
        if exc.status in (400, 404, 422):
            os.unlink(path)
        raise
    if os.path.exists(path):
        os.unlink(path)


def upload_object(o, full, token):
    act = (o.get("actions") or {}).get("upload")
    if not act:
        if o.get("authenticated") is not True:
            raise ValueError("hub did not confirm the stored object")
        return
    href, header = act["href"], act.get("header") or {}
    if "chunk_size" in header:  # multipart: numbered part URLs, then the completion call
        multipart(o, full, token, href, header)
    else:
        with open(full, "rb") as f: data = f.read()
        http("PUT", href, None, data, header)
    ver = (o.get("actions") or {}).get("verify")
    if ver:
        if urllib.parse.urlsplit(ver["href"])[:2] != urllib.parse.urlsplit(ORIGIN)[:2]:
            raise ValueError("unexpected upload verification origin")
        call_json("POST", ver["href"], token, {"oid": o["oid"], "size": o["size"]}, LFS, LFS)

def cmd_upload(a):
    token = need_token()
    ns, name = split_repo(a.repo)
    root = os.path.abspath(a.dir)
    if not os.path.isdir(root): print(f"fw upload: {a.dir} is not a folder.", file=sys.stderr); return 2
    files = list_files(root)
    if not files: print("fw upload: the folder has no files.", file=sys.stderr); return 2
    seg = {"model": "models", "dataset": "datasets"}[a.type]
    lfs_prefix = "" if a.type == "model" else "datasets/"
    private_id = getattr(a, "private_repo", None)
    scope = ""
    try:
        if private_id is not None:
            if not re.fullmatch(r"rp_[A-Za-z0-9]+", private_id):
                raise ValueError("expected a private repository ID")
            repos = call_json("GET", "/api/fw/v1/repos", token)["repos"]
            if not any(r.get("private") is True and r.get("id") == private_id and r["name"] == a.repo
                       and r["type"] == a.type and r["status"] != "removed" for r in repos):
                raise ValueError("private repository identity or visibility mismatch")
            scope = "?private_repo=" + private_id
        samples = []
        for rel, full in files:
            with open(full, "rb") as f: samples.append({"path": rel, "size": os.path.getsize(full), "sample": base64.b64encode(f.read(512)).decode()})
        pre = call_json("POST", f"/api/{seg}/{ns}/{name}/preupload/main{scope}", token, {"files": samples})
        mode = {f["path"]: f for f in pre.get("files", [])}
        lfs, regular = {}, []
        for rel, full in files:
            m = mode.get(rel, {})
            if m.get("shouldIgnore"): continue
            if m.get("uploadMode", "lfs") == "lfs": lfs[rel] = (sha_of(full), os.path.getsize(full), full)
            else: regular.append((rel, full))
        print(f"{len(lfs) + len(regular)} file(s): {len(lfs)} large, {len(regular)} small.")
        if lfs:
            objs = {oid: size for oid, size, _ in lfs.values()}
            batch = call_json("POST", f"/{lfs_prefix}{ns}/{name}.git/info/lfs/objects/batch{scope}", token,
                {"operation": "upload", "transfers": ["basic", "multipart"], "hash_algo": "sha256", "objects": [{"oid": k, "size": v} for k, v in objs.items()]}, LFS, LFS)
            by_oid = {o["oid"]: o for o in batch.get("objects", [])}
            for rel, (oid, size, full) in lfs.items():
                e = (by_oid.get(oid) or {}).get("error")
                if e: print(f"fw upload: {rel} refused: {e.get('message', e)}", file=sys.stderr); return 1
                if oid not in by_oid or by_oid[oid].get("size") != size:
                    raise ValueError("missing or inconsistent upload reservation")
            sent = set()
            for i, (rel, (oid, size, full)) in enumerate(lfs.items(), 1):
                if oid in sent:
                    continue
                sent.add(oid)
                print(f"  [{i}/{len(lfs)}] {rel} ({human(size)})"); upload_object(by_oid[oid], full, token)
        lines = [{"key": "header", "value": {"summary": a.message}}]
        for rel, full in regular:
            with open(full, "rb") as f: lines.append({"key": "file", "value": {"path": rel, "content": base64.b64encode(f.read()).decode(), "encoding": "base64"}})
        for rel, (oid, size, _f) in lfs.items(): lines.append({"key": "lfsFile", "value": {"path": rel, "algo": "sha256", "oid": oid, "size": size}})
        body = ("\n".join(json.dumps(l) for l in lines) + "\n").encode()
        _, _, raw = http("POST", f"{ORIGIN}/api/{seg}/{ns}/{name}/commit/main{scope}", token, body, {"Accept": "application/json"}, "application/x-ndjson")
        res = json.loads(raw) if raw else {}
    except ApiError as e:
        print(f"fw upload: {e}", file=sys.stderr); return 1
    except ValueError as exc:
        print(f"fw upload failed: {exc}", file=sys.stderr)
        return 1
    except (OSError, KeyboardInterrupt):
        print("fw upload interrupted. Check repo status before retrying the same command. "
              "Completed parts can resume while the reservation is active.", file=sys.stderr)
        return 1
    print(f"committed {str(res.get('commitOid', ''))[:12]}. Every file is scanned before anyone can download it.")
    print(f"check progress: fw repo status {a.repo}")
    return 0

def cmd_repo_check(a):
    """Read-only upload preflight. Never display account identifiers or server error bodies."""
    problems = []
    try:
        limits = call_json("GET", "/api/fw/v1/limits")
        health = call_json("GET", "/api/fw/v1/scan/health")
        if limits.get("open") is not True:
            problems.append("Uploads are paused.")
        if limits["site"]["full"] is not False:
            problems.append("Site storage is full or unavailable.")
        if health.get("ok") is not True or limits.get("scanning_delayed") is not False:
            problems.append("The scanner is delayed or unavailable.")
        token = read_token()
        if not token:
            problems.append("Run fw login with a freeweights.write key.")
        else:
            who = call_json("GET", "/api/whoami-v2", token)
            if "freeweights.write" not in (who.get("allternit") or {}).get("scopes", []):
                problems.append("The key needs account-wide freeweights.write access.")
            account = call_json("GET", "/api/fw/v1/account", token)
            if account.get("status") != "active":
                problems.append("An active Freeweights profile is required.")
            if not account.get("rules_accepted_at"):
                problems.append("Review the upload rules on the Freeweights account page.")
            used = account["usage"]
            if used["repos"] >= limits["limits"]["repos_per_user"]:
                problems.append("The repository limit has been reached.")
            if sum(used[k] for k in ("public_bytes", "private_bytes", "quarantine_bytes")) >= limits["limits"]["user_cap_bytes"]:
                problems.append("Account storage is full.")
            listing = call_json("GET", "/api/fw/v1/repos", token)
            if listing.get("supports_expected_repo_id") is not True:
                problems.append("This server lacks guarded rename and deletion support.")
    except ApiError as exc:
        problems.append({401: "Run fw login again.", 403: "Check the key's Freeweights scopes and account permissions.",
                         404: "Check the Freeweights profile and server version."}.get(exc.status, f"Readiness check returned HTTP {exc.status}."))
    except (KeyError, TypeError, AttributeError, ValueError, OSError, HTTPException):
        problems.append("The server did not return complete readiness information.")
    print(json.dumps({"checks_passed": not problems, "problems": problems}))
    return int(bool(problems))


def cmd_repo_mutate(a):
    ns, name = split_repo(a.repo)
    if not re.fullmatch(r"rp_[A-Za-z0-9]+", a.id):
        print("Use the stable ID from fw repo status.", file=sys.stderr)
        return 2
    token = need_token()
    submitted = False
    try:
        listing = call_json("GET", "/api/fw/v1/repos", token)
        if listing.get("supports_expected_repo_id") is not True:
            print("This server cannot guard against a reused repository name.", file=sys.stderr)
            return 1
        matches = [r for r in listing["repos"] if r["id"] == a.id and r["name"] == a.repo and r["status"] != "removed"]
        if len(matches) != 1:
            print("Repository identity changed. Refresh fw repo status.", file=sys.stderr)
            return 1
        payload = {"expectedRepoId": a.id, "type": matches[0]["type"]}
        if a.repo_cmd == "rename":
            if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,95}", a.new_name) or a.new_name == name:
                print("Choose a different repository name without a namespace.", file=sys.stderr)
                return 2
            payload.update(fromRepo=a.repo, toRepo=ns + "/" + a.new_name)
            method, path = "POST", "/api/repos/move"
        else:
            payload.update(name=name, organization=ns)
            method, path = "DELETE", "/api/repos/delete"
        submitted = True
        receipt = call_json(method, path, token, payload)
        if method == "DELETE" and receipt.get("deletedRepoId") != a.id:
            raise ValueError("missing deletion receipt")
        after = call_json("GET", "/api/fw/v1/repos", token)["repos"]
        current = [r["name"] for r in after if r["id"] == a.id]
        if current != ([payload["toRepo"]] if method == "POST" else []):
            raise ValueError("unexpected state")
        print("Rename verified." if method == "POST" else "Removal verified. Storage cleanup is asynchronous.")
        return 0
    except (ApiError, OSError, HTTPException, AttributeError, KeyError, ValueError, TypeError):
        print("Change unconfirmed. Check fw repo status before retrying." if submitted else
              "Cannot verify repository identity. No change requested.", file=sys.stderr)
        return 1


def cmd_repo_status(a):
    try: repos = call_json("GET", "/api/fw/v1/repos", need_token())["repos"]
    except ApiError as e: print(f"fw repo status: {e}", file=sys.stderr); return 1
    if a.repo: repos = [r for r in repos if r["name"] == a.repo]
    if not repos: print("no repos" + (f" named {a.repo}" if a.repo else "") + " yet."); return 1 if a.repo else 0
    for r in repos:
        print(("private" if r.get("private") else "public") + "  " + r["id"])
        s = r["scans"]
        print(f"{r['name']}  {r['type']}  {r['status']}  {human(r['bytes'])}")
        print(f"  scans: {s['clean']} clean, {s['scanning'] + s['queued']} waiting, {s['held']} held, {s['error']} error" + (f" ({', '.join(s['held_codes'])})" if s.get("held_codes") else ""))
    return 0

def cmd_community(a):
    action, target = a.action, a.target
    method, body, token = "GET", None, None
    try:
        if action in ("like", "unlike", "likers"):
            if a.org:
                raise ValueError("use --dataset for dataset repositories")
            owner, name = split_repo(target)
            if not all(re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9._-]*", part) for part in (owner, name)):
                raise ValueError("invalid repository name")
            kind = "datasets" if a.dataset else "models"
            route = f"/api/{kind}/{owner}/{name}/" + ("likers" if action == "likers" else "like")
            method = {"like": "POST", "unlike": "DELETE", "likers": "GET"}[action]
        else:
            if a.dataset or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{1,41}", target):
                raise ValueError("supply a user or organization handle")
            if action in ("follow", "unfollow"):
                route = "/api/fw/v1/follows"
                method = "POST" if action == "follow" else "DELETE"
                body = {"target": {"type": "org" if a.org else "user", "name": target}}
            else:
                if a.org and action in ("following", "likes"):
                    raise ValueError("this list requires a user handle")
                group = "organizations" if a.org or action == "members" else "users"
                route = f"/api/{group}/{target}/{action}"
        if a.offset is not None:
            if a.offset < 0 or method != "GET" or action == "overview":
                raise ValueError("--offset requires a list and a nonnegative number")
            route += f"?offset={a.offset}"
        if method != "GET":
            token = need_token()
        result = call_json(method, route, token, body)
        print(json.dumps(result, ensure_ascii=True))
        return 0
    except (ApiError, OSError, HTTPException, ValueError) as exc:
        print(f"fw community: {exc}", file=sys.stderr)
        return 1


def main(argv=None):
    global ORIGIN
    ap = argparse.ArgumentParser(prog="fw"); sub = ap.add_subparsers(dest="cmd", required=True)
    social = sub.add_parser("community", help="view profiles or manage public likes and follows")
    social.add_argument("action", choices=["overview", "members", "followers", "following", "likes", "likers",
                                           "follow", "unfollow", "like", "unlike"])
    social.add_argument("target", help="handle or owner/repository")
    social.add_argument("--org", action="store_true", help="organization handle")
    social.add_argument("--dataset", action="store_true", help="dataset repository")
    social.add_argument("--offset", type=int, help="skip this many rows when reading lists")
    probe = sub.add_parser("mirror-check", help="compare Hub HEAD metadata with a signed manifest")
    probe.add_argument("manifest")
    probe.add_argument("path", help="exact file path from the signed manifest")
    probe.add_argument("--mirror", dest="hub", required=True, help="HTTPS Hub endpoint")
    probe.add_argument("--pubkey", default=DEFAULT_PUB)
    inspect = sub.add_parser("inspect", help="inspect local GGUF or Safetensors metadata offline")
    inspect.add_argument("file")
    appeal = sub.add_parser("appeal", help="check a removal appeal or file it with --file")
    appeal.add_argument("repo_id", help="your removed repository ID (rp_...)")
    appeal.add_argument("--file", help="UTF-8 text of the appeal")
    g = sub.add_parser("get", help="download and verify a model"); g.add_argument("manifest", help="model id, manifest URL or manifest path"); g.add_argument("--dir")
    v = sub.add_parser("verify", help="check a downloaded folder"); v.add_argument("dir"); v.add_argument("manifest", help="model id, manifest URL or manifest path")
    for p in (g, v): p.add_argument("--pubkey", default=DEFAULT_PUB); p.add_argument("--no-verify-sig", action="store_true")
    i = sub.add_parser("info", help="print a model's card"); i.add_argument("model", help="model id (org/name), its name, or a manifest path")
    se = sub.add_parser("search", help="find models and print their cards"); se.add_argument("words", nargs="+")
    se.add_argument("--limit", type=int, default=20, help="most matches to list (default 20)"); se.add_argument("--cards", type=int, default=3, help="print full cards when there are at most this many matches (default 3)")
    se.add_argument("--local", action="store_true", help="search the catalog in this repository checkout instead of the live API")
    ru = sub.add_parser("run", help="show how to run a model: Allternit Cloud call if it is there, else a local command"); ru.add_argument("model", help="model id (org/name) or its name")
    ru.add_argument("--remote", action="store_true", help="read from the live hub API"); ru.add_argument("--overlay", help="read the Allternit Cloud map from this JSON file")
    for p in (i, se): p.add_argument("--remote", action="store_true", help=f"read from {ORIGIN} (the default when installed; search always uses the live API unless --local)"); p.add_argument("--width", type=int, help="card width in columns (at least 60; default: the terminal, up to 100)")
    for p in (g, v, i, se, ru):
        p.add_argument("--origin", help="catalog and manifest server (default: $FREEWEIGHTS_URL or https://freeweights.allternit.com)")
    g.add_argument("--mirror", action="append", default=[], help="a Hugging Face-compatible hub to try first for file bytes (repeatable; also $FREEWEIGHTS_MIRROR, comma-separated). Files must still match the signed manifest.")
    lg = sub.add_parser("login", help="save an alt_ key with the freeweights.write scope"); lg.add_argument("--token", help="the key (otherwise prompted, or read from $FW_TOKEN)")
    lg.add_argument("--require-write", action="store_true", help="verify account-wide Freeweights write access before saving")
    wh = sub.add_parser("whoami", help="show the account the saved key belongs to")
    rp = sub.add_parser("repo", help="create a repo or read its scan status"); rps = rp.add_subparsers(dest="repo_cmd", required=True)
    rc = rps.add_parser("create", help="create a repo under your handle (public by default)"); rc.add_argument("repo", help="<handle>/<name>"); rc.add_argument("--type", choices=["model", "dataset"], default="model")
    rc.add_argument("--private", action="store_true", help="require personal private storage")
    pf = rps.add_parser("files", help="list or download a private file from the current scanned commit")
    pf.add_argument("repo_id")
    pf.add_argument("--path")
    pf.add_argument("--output")
    check = rps.add_parser("check", help="read-only account, scanner and lifecycle readiness")
    rename = rps.add_parser("rename", help="rename a repository using its stable ID")
    delete = rps.add_parser("delete", help="delete a repository and its stored files using its stable ID")
    for command in (rename, delete):
        command.add_argument("repo", help="handle/name")
        command.add_argument("--id", required=True, help="exact rp_ ID from fw repo status")
    rename.add_argument("new_name", help="new name under the same handle")
    rs = rps.add_parser("status", help="state of your repos and their scans"); rs.add_argument("repo", nargs="?", help="<handle>/<name> (default: all)")
    up = sub.add_parser("upload", help="upload a folder to a repo you own"); up.add_argument("dir"); up.add_argument("repo", help="<handle>/<name>")
    up.add_argument("--private-repo", help="require this private repository ID at every upload step")
    up.add_argument("--type", choices=["model", "dataset"], default="model"); up.add_argument("--message", default="Upload with fw")
    for p in (lg, wh, rc, rs, pf, up, check, rename, delete): p.add_argument("--origin", help="server (default: $FREEWEIGHTS_URL or https://freeweights.allternit.com)")
    a = ap.parse_args(argv)
    if getattr(a, "origin", None): ORIGIN = a.origin.rstrip("/")
    MIRRORS.extend(u.rstrip("/") for u in getattr(a, "mirror", []) if u)
    if a.cmd == "community": return cmd_community(a)
    if a.cmd == "mirror-check":
        try:
            with tempfile.TemporaryDirectory(prefix="fw-") as work:
                with contextlib.redirect_stdout(sys.stderr):
                    manifest, _, _ = load_manifest(a.manifest, work, a.pubkey, False)
                print(json.dumps(check_mirror(manifest, a.hub, a.path), sort_keys=True))
            return 0
        except (OSError, ValueError, KeyError, HTTPException) as e:
            print(f"fw mirror-check: {e}", file=sys.stderr)
            return 1
    if a.cmd == "inspect":
        from freeweights_cli.inspect_weights import inspect_file
        try:
            print(json.dumps(inspect_file(a.file), sort_keys=True))
            return 0
        except (ValueError, OSError, RecursionError) as e:
            print(f"fw inspect: {e}", file=sys.stderr)
            return 1
    if a.cmd == "appeal":
        if not re.fullmatch("rp_[0-9A-Za-z]+", a.repo_id):
            ap.error("expected a repository ID from your account")
        try:
            body = None
            if a.file:
                with open(a.file, encoding="utf8") as f:
                    note = f.read(5001)
                if not note.strip() or len(note) > 5000:
                    ap.error("an appeal needs 1 to 5000 characters")
                body = {"body": note}
            result = call_json("POST" if body else "GET", "/api/fw/v1/appeals/" + a.repo_id, need_token(), body)
            print(json.dumps({k: result[k] for k in ("id", "status", "created_at", "updated_at")}))
            return 0
        except (ApiError, OSError, ValueError, KeyError) as e:
            print(f"fw appeal: {e}", file=sys.stderr)
            return 1
    if a.cmd == "repo": return {"create": cmd_repo_create, "status": cmd_repo_status, "files": cmd_private_files,
                                "check": cmd_repo_check, "rename": cmd_repo_mutate, "delete": cmd_repo_mutate}[a.repo_cmd](a)
    return {"login": cmd_login, "whoami": cmd_whoami, "upload": cmd_upload, "get": cmd_get, "verify": cmd_verify, "info": cmd_info, "search": cmd_search, "run": cmd_run}[a.cmd](a)

if __name__ == "__main__": sys.exit(main())
