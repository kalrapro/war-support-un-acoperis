#!/usr/bin/env python3
"""Publicare aplicații Android în Google Play prin Android Publisher API v3.

Autentificare: cont de serviciu (JSON) invitat în Play Console.
  PLAY_SERVICE_ACCOUNT_JSON = cale către fișierul JSON sau conținutul JSON.
"""
import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import requests

API = os.environ.get("PLAY_API_BASE", "https://androidpublisher.googleapis.com").rstrip("/")
SCOPE = "https://www.googleapis.com/auth/androidpublisher"
TRACKS_STD = ("internal", "alpha", "beta", "production")
NOTES_MAX = 500


class PlayError(RuntimeError):
    pass


def log(msg):
    print(f"[play] {msg}", file=sys.stderr, flush=True)


def session():
    if os.environ.get("PLAY_API_BASE") and os.environ.get("PLAY_FAKE_AUTH") == "1":
        return requests.Session()  # doar pentru teste cu server local
    raw = os.environ.get("PLAY_SERVICE_ACCOUNT_JSON") or os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    if not raw:
        raise PlayError("Lipsește PLAY_SERVICE_ACCOUNT_JSON (cale sau conținut JSON al contului de serviciu).")
    from google.auth.transport.requests import AuthorizedSession
    from google.oauth2 import service_account

    if raw.lstrip().startswith("{"):
        info = json.loads(raw)
    else:
        p = Path(raw).expanduser()
        if not p.is_file():
            raise PlayError(f"Fișierul contului de serviciu nu există: {p}")
        info = json.loads(p.read_text())
    if info.get("type") != "service_account":
        raise PlayError("JSON-ul nu este o cheie de cont de serviciu (type != service_account).")
    creds = service_account.Credentials.from_service_account_info(info, scopes=[SCOPE])
    log(f"cont de serviciu: {info.get('client_email')}")
    return AuthorizedSession(creds)


def call(s, method, url, ok=(200, 204), **kw):
    kw.setdefault("timeout", 120)
    r = s.request(method, url, **kw)
    if r.status_code not in ok:
        try:
            msg = r.json()["error"]["message"]
        except Exception:
            msg = r.text[:500]
        raise PlayError(f"{method} {url.replace(API, '')} -> HTTP {r.status_code}: {msg}")
    return r


class Edit:
    """Tranzacție Play: nimic nu devine vizibil până la commit."""

    def __init__(self, s, package):
        self.s, self.package = s, package
        self.base = f"{API}/androidpublisher/v3/applications/{package}/edits"
        self.id = None

    def __enter__(self):
        self.id = call(self.s, "POST", self.base, json={}).json()["id"]
        self.url = f"{self.base}/{self.id}"
        return self

    def __exit__(self, exc_type, *_):
        if self.id:  # după commit id-ul e golit; altfel edit-ul se abandonează
            try:
                self.s.request("DELETE", self.url, timeout=30)
            except Exception:
                pass

    def tracks(self):
        return call(self.s, "GET", f"{self.url}/tracks").json().get("tracks", [])

    def track(self, name):
        r = self.s.request("GET", f"{self.url}/tracks/{name}", timeout=60)
        return r.json() if r.status_code == 200 else {"track": name, "releases": []}

    def set_track(self, name, releases):
        return call(self.s, "PUT", f"{self.url}/tracks/{name}", json={"track": name, "releases": releases}).json()

    def upload(self, path, kind="bundles"):
        up = f"{API}/upload/androidpublisher/v3/applications/{self.package}/edits/{self.id}/{kind}"
        size = os.path.getsize(path)
        log(f"încarc {path} ({size / 1e6:.1f} MB)")
        start = call(
            self.s, "POST", up, params={"uploadType": "resumable"},
            headers={"X-Upload-Content-Type": "application/octet-stream", "X-Upload-Content-Length": str(size)},
        )
        with open(path, "rb") as f:
            r = call(
                self.s, "PUT", start.headers["Location"], data=f, timeout=1800,
                headers={"Content-Type": "application/octet-stream", "Content-Length": str(size)},
            )
        return r.json()

    def upload_mapping(self, version_code, path):
        up = (f"{API}/upload/androidpublisher/v3/applications/{self.package}/edits/{self.id}"
              f"/apks/{version_code}/deobfuscationFiles/proguard")
        with open(path, "rb") as f:
            call(self.s, "POST", up, params={"uploadType": "media"}, data=f, timeout=600,
                 headers={"Content-Type": "application/octet-stream"})

    def set_listing(self, lang, fields):
        return call(self.s, "PATCH", f"{self.url}/listings/{lang}", json={"language": lang, **fields}).json()

    def validate(self):
        call(self.s, "POST", f"{self.url}:validate")

    def commit(self, not_sent_for_review=False):
        params = {"changesNotSentForReview": "true"} if not_sent_for_review else {}
        try:
            call(self.s, "POST", f"{self.url}:commit", params=params)
        except PlayError as e:
            # Unele aplicații cer trimiterea manuală la review din Play Console.
            if not not_sent_for_review and "changesNotSentForReview" in str(e):
                log("Play cere changesNotSentForReview; reîncerc. Trimiterea la review se face din Play Console.")
                call(self.s, "POST", f"{self.url}:commit", params={"changesNotSentForReview": "true"})
            else:
                raise
        self.id = None


def max_version_code(tracks):
    codes = [int(c) for t in tracks for rel in t.get("releases", []) for c in rel.get("versionCodes", [])]
    return max(codes, default=0)


def load_notes(notes_dir, inline):
    """Note de lansare: director cu <limbă>.txt (ex. ro-RO.txt) și/sau --notes limbă=text."""
    notes = {}
    if notes_dir:
        for p in sorted(Path(notes_dir).glob("*.txt")):
            notes[p.stem] = p.read_text(encoding="utf-8").strip()
    for item in inline or []:
        lang, sep, text = item.partition("=")
        if not sep:
            raise PlayError(f"--notes trebuie în forma limbă=text, primit: {item!r}")
        notes[lang.strip()] = text.strip()
    out = []
    for lang, text in notes.items():
        if not re.fullmatch(r"[a-z]{2,3}(-[A-Za-z0-9]{2,4})?", lang):
            raise PlayError(f"Cod de limbă invalid pentru note: {lang!r} (ex. ro, en-US)")
        if len(text) > NOTES_MAX:
            raise PlayError(f"Notele {lang} au {len(text)} caractere; maximul Play este {NOTES_MAX}.")
        if text:
            out.append({"language": lang, "text": text})
    return out


def build_release(version_codes, status, name=None, fraction=None, notes=None):
    rel = {"versionCodes": [str(c) for c in version_codes], "status": status}
    if name:
        rel["name"] = name
    if status == "inProgress":
        if fraction is None or not 0 < fraction < 1:
            raise PlayError("Pentru lansare etapizată dă --rollout între 0 și 1 (ex. 0.1).")
        rel["userFraction"] = fraction
    if notes:
        rel["releaseNotes"] = notes
    return rel


def resolve_status(args):
    if args.draft:
        return "draft"
    if args.rollout is not None and args.rollout < 1:
        return "inProgress"
    return "completed"


def out(data):
    print(json.dumps(data, ensure_ascii=False, indent=2))


def cmd_check(args):
    """Verifică accesul și întoarce starea track-urilor + următorul versionCode."""
    with Edit(session(), args.package) as e:
        tracks = e.tracks()
    out({
        "package": args.package,
        "next_version_code": max_version_code(tracks) + 1,
        "tracks": [
            {"track": t["track"], "releases": [
                {k: r.get(k) for k in ("name", "status", "versionCodes", "userFraction") if k in r}
                for r in t.get("releases", [])]}
            for t in tracks
        ],
    })


def cmd_publish(args):
    path = Path(args.file)
    if not path.is_file():
        raise PlayError(f"Fișierul nu există: {path}")
    kind = {".aab": "bundles", ".apk": "apks"}.get(path.suffix.lower())
    if not kind:
        raise PlayError("Fișierul trebuie să fie .aab sau .apk")
    notes = load_notes(args.notes_dir, args.notes)
    status = resolve_status(args)

    def attempt(status):
        with Edit(session(), args.package) as e:
            code = e.upload(str(path), kind)["versionCode"]
            if args.mapping:
                e.upload_mapping(code, args.mapping)
            e.set_track(args.track, [build_release([code], status, args.name, args.rollout, notes)])
            e.validate()
            if args.validate_only:
                log("validare reușită; nu s-a făcut commit (--validate-only)")
            else:
                e.commit(args.not_sent_for_review)
            return code

    try:
        code = attempt(status)
    except PlayError as err:
        # O aplicație care nu a fost încă publicată niciodată acceptă doar release-uri draft.
        if status != "draft" and "draft app" in str(err).lower():
            log("Aplicația este încă în stare draft în Play Console; public ca draft.")
            status = "draft"
            code = attempt(status)
        else:
            raise
    out({"package": args.package, "track": args.track, "versionCode": code, "status": status,
         "committed": not args.validate_only})


def cmd_promote(args):
    with Edit(session(), args.package) as e:
        src = e.track(args.from_track).get("releases", [])
        live = [r for r in src if r.get("versionCodes")]
        if not live:
            raise PlayError(f"Track-ul {args.from_track} nu are niciun release de promovat.")
        rel = max(live, key=lambda r: max(int(c) for c in r["versionCodes"]))
        status = resolve_status(args)
        notes = load_notes(args.notes_dir, args.notes) or rel.get("releaseNotes")
        e.set_track(args.to_track, [build_release(rel["versionCodes"], status, rel.get("name"), args.rollout, notes)])
        e.validate()
        if not args.validate_only:
            e.commit(args.not_sent_for_review)
    out({"package": args.package, "from": args.from_track, "to": args.to_track,
         "versionCodes": rel["versionCodes"], "status": status, "committed": not args.validate_only})


def cmd_rollout(args):
    """Modifică procentul unei lansări etapizate sau o finalizează/oprește."""
    with Edit(session(), args.package) as e:
        rels = e.track(args.track).get("releases", [])
        cur = next((r for r in rels if r.get("status") in ("inProgress", "halted")), None)
        if not cur:
            raise PlayError(f"Nu există lansare etapizată activă pe {args.track}.")
        if args.halt:
            cur["status"] = "halted"
        elif args.fraction >= 1:
            cur["status"] = "completed"
            cur.pop("userFraction", None)
        else:
            cur["status"], cur["userFraction"] = "inProgress", args.fraction
        e.set_track(args.track, [cur])
        e.commit()
    out({"package": args.package, "track": args.track, "status": cur["status"],
         "userFraction": cur.get("userFraction")})


def cmd_listing(args):
    fields = {}
    for key, val, limit in (("title", args.title, 30), ("shortDescription", args.short, 80),
                            ("fullDescription", args.full, 4000)):
        if val is None:
            continue
        if val.startswith("@"):
            val = Path(val[1:]).read_text(encoding="utf-8").strip()
        if len(val) > limit:
            raise PlayError(f"{key}: {len(val)} caractere, maxim {limit}.")
        fields[key] = val
    if not fields:
        raise PlayError("Dă cel puțin unul dintre --title, --short, --full.")
    with Edit(session(), args.package) as e:
        e.set_listing(args.lang, fields)
        e.validate()
        if not args.validate_only:
            e.commit()
    out({"package": args.package, "language": args.lang, "updated": sorted(fields),
         "committed": not args.validate_only})


def detect_project(root):
    root = Path(root)
    if (root / "pubspec.yaml").is_file():
        return "flutter", root
    if any((root / n).is_file() for n in ("capacitor.config.ts", "capacitor.config.json", "capacitor.config.js")):
        return "capacitor", root / "android"
    if (root / "app.json").is_file() and (root / "android").is_dir():
        return "react-native", root / "android"
    for d in (root, root / "android"):
        if any((d / n).is_file() for n in ("settings.gradle", "settings.gradle.kts")):
            return "gradle", d
    raise PlayError(f"Nu am găsit proiect Android în {root} (Gradle, Flutter, Capacitor sau React Native).")


def cmd_build(args):
    """Construiește AAB-ul de release semnat, fără a modifica fișierele proiectului."""
    kind, android_dir = detect_project(args.project)
    env = {k: os.environ.get(k) for k in
           ("ANDROID_KEYSTORE_FILE", "ANDROID_KEYSTORE_PASSWORD", "ANDROID_KEY_ALIAS", "ANDROID_KEY_PASSWORD")}
    signing = all(env.values())
    if any(env.values()) and not signing:
        raise PlayError("Semnare incompletă; lipsesc: " + ", ".join(k for k, v in env.items() if not v))
    if signing and not Path(env["ANDROID_KEYSTORE_FILE"]).is_file():
        raise PlayError(f"Keystore inexistent: {env['ANDROID_KEYSTORE_FILE']}")

    if kind == "flutter":
        if signing:
            log("Flutter: variabilele ANDROID_KEY* sunt ignorate; semnarea vine din android/key.properties.")
        cmd = ["flutter", "build", "appbundle", "--release"]
        if args.version_code:
            cmd += ["--build-number", str(args.version_code)]
        if args.version_name:
            cmd += ["--build-name", args.version_name]
        cwd, search = Path(args.project), Path(args.project) / "build/app/outputs/bundle"
    else:
        if kind == "capacitor":
            subprocess.run(["npx", "cap", "sync", "android"], cwd=args.project, check=True)
        gradlew = android_dir / "gradlew"
        cmd = [str(gradlew.resolve()) if gradlew.is_file() else "gradle", f":{args.module}:bundle{args.variant}"]
        # Proprietățile android.injected.* sunt citite de Android Gradle Plugin.
        if args.version_code:
            cmd.append(f"-Pandroid.injected.version.code={args.version_code}")
        if args.version_name:
            cmd.append(f"-Pandroid.injected.version.name={args.version_name}")
        if signing:
            cmd += [
                f"-Pandroid.injected.signing.store.file={Path(env['ANDROID_KEYSTORE_FILE']).resolve()}",
                f"-Pandroid.injected.signing.store.password={env['ANDROID_KEYSTORE_PASSWORD']}",
                f"-Pandroid.injected.signing.key.alias={env['ANDROID_KEY_ALIAS']}",
                f"-Pandroid.injected.signing.key.password={env['ANDROID_KEY_PASSWORD']}",
            ]
        cwd, search = android_dir, android_dir / args.module / "build/outputs/bundle"

    log(f"proiect {kind}; rulez: " + " ".join(re.sub(r"(password=).*", r"\1***", c) for c in cmd))
    subprocess.run(cmd, cwd=cwd, check=True)
    bundles = sorted(search.rglob("*.aab"), key=lambda p: p.stat().st_mtime)
    if not bundles:
        raise PlayError(f"Build reușit, dar nu am găsit .aab în {search}")
    aab = bundles[-1]
    mapping = next(iter(sorted((cwd / args.module / "build/outputs/mapping").rglob("mapping.txt"))), None) \
        if kind != "flutter" else None
    out({"type": kind, "aab": str(aab), "mapping": str(mapping) if mapping else None,
         "signed_by_injection": bool(signing and kind != "flutter")})


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p, release=False):
        p.add_argument("--package", required=True, help="applicationId, ex. ro.exemplu.app")
        if release:
            p.add_argument("--draft", action="store_true", help="salvează ca draft, fără lansare")
            p.add_argument("--rollout", type=float, help="fracție utilizatori 0-1 (lansare etapizată)")
            p.add_argument("--notes-dir", help="director cu <limbă>.txt")
            p.add_argument("--notes", action="append", help="limbă=text; repetabil")
            p.add_argument("--validate-only", action="store_true", help="validează fără commit")
            p.add_argument("--not-sent-for-review", action="store_true")

    p = sub.add_parser("check", help="verifică accesul; afișează track-urile și următorul versionCode")
    common(p)
    p.set_defaults(fn=cmd_check)

    p = sub.add_parser("build", help="construiește AAB semnat")
    p.add_argument("--project", default=".")
    p.add_argument("--module", default="app")
    p.add_argument("--variant", default="Release")
    p.add_argument("--version-code", type=int)
    p.add_argument("--version-name")
    p.set_defaults(fn=cmd_build)

    p = sub.add_parser("publish", help="încarcă AAB/APK și creează release pe un track")
    common(p, release=True)
    p.add_argument("--file", required=True)
    p.add_argument("--track", default="internal", help="internal | alpha | beta | production | track personalizat")
    p.add_argument("--name", help="numele release-ului")
    p.add_argument("--mapping", help="mapping.txt R8/ProGuard")
    p.set_defaults(fn=cmd_publish)

    p = sub.add_parser("promote", help="promovează ultimul release între track-uri")
    common(p, release=True)
    p.add_argument("--from", dest="from_track", required=True)
    p.add_argument("--to", dest="to_track", required=True)
    p.set_defaults(fn=cmd_promote)

    p = sub.add_parser("rollout", help="modifică/finalizează/oprește lansarea etapizată")
    common(p)
    p.add_argument("--track", default="production")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--fraction", type=float)
    g.add_argument("--halt", action="store_true")
    p.set_defaults(fn=cmd_rollout)

    p = sub.add_parser("listing", help="actualizează fișa din magazin (text)")
    common(p)
    p.add_argument("--lang", required=True, help="ex. ro, en-US")
    p.add_argument("--title", help="text sau @fișier")
    p.add_argument("--short", help="text sau @fișier")
    p.add_argument("--full", help="text sau @fișier")
    p.add_argument("--validate-only", action="store_true")
    p.set_defaults(fn=cmd_listing)

    args = ap.parse_args(argv)
    try:
        args.fn(args)
    except PlayError as e:
        print(f"EROARE: {e}", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as e:
        print(f"EROARE: build eșuat (cod {e.returncode})", file=sys.stderr)
        return e.returncode or 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
