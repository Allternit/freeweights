"""Prepare one replacement privately. Only an independently approved bundle can be signed."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import subprocess
import tempfile

import build_catalog as build
import review_revision as review
from publication_release import daily, digest, require

release = review.release
ROOT = daily.ROOT
CATALOG = daily.CAT / "catalog.json"
PENDING = ROOT / ".pending/revision.json"


def clean():
    require(not subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT),
            "use a clean disposable release checkout")
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()


def pin_for(evidence):
    p = evidence["proposed"]
    return dict(id=p["repo"], sha=p["pinned_commit"], section=p["section"],
                license=p["license_id"].lower(), task=p["pipeline_tag"], fingerprint=evidence["fingerprint"])


def replacement_catalog(catalog, pin, manifest, formats, parameters):
    """Replace only file facts. Preserve discovery, policy, human labels and section counts."""
    rows = list(catalog["models"])
    matches = [i for i, r in enumerate(rows) if r["id"].lower() == pin["id"].lower()]
    require(len(matches) == 1, "missing or ambiguous catalog entry")
    i = matches[0]
    old = rows[i]
    release.check_catalog([pin], catalog)
    require(old["license_class"] == "permissive" and not old.get("requires_terms")
            and not old.get("abliterated") and old["relation"]["type"] == "base"
            and not old.get("base_model"), "restricted or derived catalog entry")
    require(formats and set(formats) == set(old["formats"]), "format changes need dedicated review")
    require(parameters is None or type(parameters) is int and parameters >= 0, "invalid parameter count")
    rows[i] = dict(old, total_size=sum(f["size"] for f in manifest["files"]), params=parameters)
    return old, rows[i], dict(catalog, models=rows)


def file_diff(before, after):
    def index(files):
        result = {}
        for f in files:
            name = f["path"]
            require(name and not set(name.split("/")).intersection(("", ".", ".."))
                    and "\\" not in name and name not in result, "invalid or duplicate manifest path")
            result[name] = f
        return result
    a, b = index(before), index(after)
    return [dict(path=k, before=a.get(k), after=b.get(k)) for k in sorted(a.keys() | b.keys())
            if a.get(k) != b.get(k)]


def check_listing(before, after, rid, expected):
    require(rid in before and before[rid] != expected and
            sorted(after) == sorted({**before, rid:expected}.items()), "unexpected manifest delta")


def check_candidate(pin, manifest):
    release.check_manifest(pin, manifest)
    base = "https://huggingface.co/" + pin["id"]
    sources = manifest["sources"]
    require(manifest["upstream"]["url"] == base + "/tree/" + pin["sha"]
            and len(sources) == 1 and sources[0]["type"] == "source"
            and sources[0]["url"] == base + "/resolve/" + pin["sha"] + "/",
            "unexpected download origin")


def reviewed_changes(before, after, evidence):
    changes = file_diff(before, after)
    weights = [dict(path=c["path"], before=(c["before"] or {}).get("sha256"),
                    after=(c["after"] or {}).get("sha256")) for c in changes
               if c["path"].lower().endswith(".safetensors")]
    require(weights == evidence["weight_files"], "weight paths or hashes changed since review")
    return changes


def checked_preview(args):
    evidence, patch = review.preview(args.repo, args.previous, args.sha,
                                     daily.discover.Client(), args.cloud_journal)
    require(evidence["approval_digest"] == args.approve, "source approval changed")
    return evidence, patch


def prepare(args):
    head = clean()
    require(not PENDING.parent.exists() and not Path(build.CACHE).exists(), "fresh checkout required")
    evidence, patch = checked_preview(args)
    pin = pin_for(evidence)
    source = dict(evidence["proposed"], publisher_fingerprint=pin["fingerprint"])
    require(build.prefetch(source) == "manifest", "unable to assemble a new manifest")
    result = daily.read(Path(build.cache_path(source)))
    require(build.batch_terms(source, result)[:3] == ("permissive", "yes", False), "policy changed")
    manifest = result["manifest"]
    check_candidate(pin, manifest)
    manifest["license"].update(id=source["license_id"], name=build.licenses.name(source["license_id"]))
    old = daily.read(release.path_for(args.repo))
    changes = reviewed_changes(old["files"], manifest["files"], evidence)
    params = (result["info"].get("safetensors") or {}).get("total")
    _, row, _ = replacement_catalog(daily.read(CATALOG), pin, manifest, result["formats"], params)
    bundle = dict(purpose="freeweights-revision-v1", head=head, review=args.approve, pin=pin,
                  previous=args.previous, proposed=evidence["proposed"], manifest=manifest, changes=changes, row=row, patch=patch,
                  registry=digest((ROOT/"ledger/registry-head.json").read_bytes()))
    checked_preview(args)
    require(clean() == head, "checkout moved")
    PENDING.parent.mkdir(mode=0o700)
    data = build.mm.canonical(bundle).encode()
    with PENDING.open("xb") as f:
        f.write(data)
    print("Review .pending/revision.json including every file change. Signing digest", digest(data))


def sign(args):
    require(args.key and args.key.is_file(), "explicit release key required")
    data = PENDING.read_bytes()
    require(digest(data) == args.sign and args.sign != args.approve, "wrong signing approval")
    bundle = json.loads(data)
    head = clean()
    require(bundle["purpose"] == "freeweights-revision-v1" and bundle["head"] == head
            and bundle["review"] == args.approve and bundle["previous"] == args.previous
            and bundle["registry"] == digest((ROOT/"ledger/registry-head.json").read_bytes()),
            "wrong checkout or review")
    evidence, _ = checked_preview(args)
    pin = pin_for(evidence)
    require(pin == bundle["pin"], "different pin")
    path = release.path_for(args.repo)
    row_path = daily.CAT/"rows"/path.name
    before = release.snapshot()
    require(sorted(before.items()) == release.registry_chain.listing_from_dir(), "unexpected baseline")
    manifest = bundle["manifest"]
    check_candidate(pin, manifest)
    previous_files = daily.read(path)["files"]
    diff = reviewed_changes(previous_files, manifest["files"], evidence)
    require(diff == bundle["changes"], "changed file report")
    catalog = daily.read(CATALOG)
    signed_ids = [r["id"] for r in catalog["models"] if r.get("manifest_url")]
    require(sorted(signed_ids) == sorted(before), "catalog and registry disagree")
    old, row, updated = replacement_catalog(catalog, pin, manifest, bundle["row"]["formats"], bundle["row"]["params"])
    require(row == bundle["row"] and old == daily.read(row_path), "inconsistent catalog row")
    check, schema = build.mm.load_validator()
    require(not check(manifest, schema) and not check(updated, daily.read(ROOT/"spec/catalog-schema.json")),
            "invalid manifest or catalog")
    frozen = dict(evidence, proposed=bundle["proposed"])
    require(review.revision_digest(frozen) == args.approve, "source fields changed")
    batch, original = review.source_batch(args.repo)
    patch = review.replacement(args.repo, original, frozen["proposed"], frozen, batch).encode()
    require(patch == bundle["patch"].encode(), "unexpected source patch")
    subprocess.run(["git", "apply", "--check", "-"], input=patch, cwd=ROOT, check=True)
    new_bytes = build.mm.canonical(manifest).encode()
    with tempfile.TemporaryDirectory(dir=PENDING.parent) as temp:
        candidate = Path(temp)/path.name
        candidate.write_bytes(new_bytes)
        require(clean() == head, "checkout moved")
        checked_preview(args)
        release.check_manifest(pin, manifest)
        build.mm.sign(str(candidate), args.repo, args.sha, str(args.key))
        require(release.verify_ledger.minisign_ok(str(candidate), release.PUB) is None, "wrong signing key")
        # No tracked file changes before verifying the candidate and checking holds after the key prompt.
        checked_preview(args)
        require(clean() == head, "checkout moved while signing")
        subprocess.run(["git", "apply", "-"], input=patch, cwd=ROOT, check=True)
        daily.atomic(row_path, build.mm.canonical(row))
        daily.atomic(CATALOG, build.mm.canonical(updated))
        os.replace(candidate, path)
        os.replace(str(candidate)+".minisig", str(path)+".minisig")
    check_listing(before, release.registry_chain.listing_from_dir(), args.repo, digest(new_bytes))
    release.check_live_baseline()
    require(not release.missing_policy(), "missing policy")
    release.check_manifest(pin, daily.read(path))
    review.check_holds(args.cloud_journal, args.repo, sorted(daily.formats.weight_sha_set(manifest["files"])),
                       pin["fingerprint"])
    prior = sorted(daily.formats.weight_sha_set(previous_files))
    review.check_holds(args.cloud_journal, args.repo, prior, digest(",".join(prior).encode()))
    require(not daily.blocklist.match(args.repo, [f["sha256"] for f in previous_files]),
            "prior release under takedown")
    release.current_heads([pin], daily.discover.Client())
    require(path.read_bytes() == new_bytes and release.verify_ledger.minisign_ok(str(path), release.PUB) is None,
            "signed candidate changed")
    check_listing(before, release.registry_chain.listing_from_dir(), args.repo, digest(new_bytes))
    release.registry_chain.snapshot(key=str(args.key))
    check_listing(before, release.snapshot().items(), args.repo, digest(new_bytes))
    release.verify([pin])
    release.run("node", "scripts/build_device_overlay.mjs")
    daily.atomic(PENDING.parent/"pins.json", build.mm.canonical([pin]))
    print("Verification receipt digest", release.approval([pin]))
    print("Local revision verified. Publication and policy refresh require separate approval.")


if __name__ == "__main__":
    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("repo", "previous", "sha"):
        p.add_argument(name)
    p.add_argument("--cloud-journal", required=True)
    p.add_argument("--approve", required=True, help="reviewed source digest for file reads and preparation")
    p.add_argument("--sign", help="separate approval of the exact prepared bundle")
    p.add_argument("--key", type=Path)
    args = p.parse_args()
    if bool(args.sign) != bool(args.key):
        p.error("supply --sign and --key together")
    with (daily.BATCH/"batch1-waves.json").open() as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        (sign if args.sign else prepare)(args)
