"""Build a clean, versioned fnOS package. Signing is enabled by default."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
from urllib.request import urlopen
import uuid

ROOT = Path(__file__).resolve().parent
PACKAGE = ROOT / "huangguo"
# fnOS manifest value -> CPU architecture in the download name.
PLATFORMS = {"x86": "x86_64", "arm": "arm64"}
# name on disk, npm archive path, entry, archive SHA-256, module SHA-256
ASSETS = (
    ("trim-app.mjs", "@trimjs/web-app/-/web-app-0.7.0.tgz", "package/dist/index.js",
     "fbb0704664e9a5d23887183fb2132606e4fcd445b55d689840f2bb015fedb86a",
     "589e8d1dd5ffce5ac033b9aab54d61f72d39acab3373fc63eeef6d4ef89b65fd"),
    ("artplayer.min.js", "artplayer/-/artplayer-5.4.0.tgz", "package/dist/artplayer.js",
     "42b269a66b9658d53f9a92572bb36d656ea9af56254a387b3a69c7ddea43979e",
     "f1db1fa3406aa6d41baa7c554749429a8e79f99d56a794bde23345eb9c07573f"),
    ("hls.min.js", "hls.js/-/hls.js-1.6.15.tgz", "package/dist/hls.light.min.js",
     "d1e3fb5d876fae924a1073d8c6cef04c5ccd327a4bddc9e8ece575b0aad68742",
     "9467b9a3278bce740773e59423409a02fbcbb8dc668371f17198b18c2a1ab336"),
    ("mediabunny.min.mjs", "mediabunny/-/mediabunny-1.66.8.tgz", "package/dist/bundles/mediabunny.min.mjs",
     "250b5175d647f969745d4eab351d39a3a0bd2039eac1c0444ebe87e4d301b2c2",
     "e3792bdb58f6ea8de3d74a30b380057661a7621447a54df21090a0b3c8da8d8b"),
)


def prepare_modules(src):
    """Use local assets when available. Only write verified files into the staging tree."""
    for name, archive_path, entry, archive_digest, module_digest in ASSETS:
        module = src / "app/www" / name
        if module.is_file():
            content = module.read_bytes()
        else:
            with urlopen("https://registry.npmjs.org/" + archive_path, timeout=30) as response:
                data = response.read(12 * 1024 * 1024)
            if hashlib.sha256(data).hexdigest() != archive_digest:
                raise ValueError(f"Unexpected archive checksum for {archive_path}")
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
                content = archive.extractfile(entry).read()
        if hashlib.sha256(content).hexdigest() != module_digest:
            raise ValueError(f"Expected unmodified {entry} from {archive_path} for {name}")
        if not module.exists():
            module.write_bytes(content)


def prepare_icons(src):
    images = src / "app/ui/images"
    images.mkdir(parents=True, exist_ok=True)
    for size, original in ((64, "ICON.PNG"), (256, "ICON_256.PNG")):
        shutil.copyfile(src / original, images / f"icon_{size}.png")


def manifest_fields(text):
    return {key.strip(): value.strip() for line in text.splitlines()
            if "=" in line and not line.startswith("#")
            for key, value in [line.split("=", 1)]}


def manifest_version(text):
    versions = re.findall(r"(?m)^version[ \t]*=[ \t]*(.*)$", text)
    if len(versions) != 1 or not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", versions[0].strip()):
        raise ValueError("Expected a single version=X.Y.Z in manifest")
    return versions[0].strip()


def asset_url(web, name, version):
    # Same-version local builds must invalidate immutable browser caches too.
    digest = hashlib.sha256((web / name).read_bytes()).hexdigest()[:16]
    return f"{name}?v={version}&rev={digest}"


def prepare_version(src):
    """Stamp the staging copy only. Keep upstream asset versions unchanged."""
    manifest = src / "manifest"
    raw = manifest.read_text("utf8")
    version = manifest_version(raw)
    app = src / "app"
    server = app / "server.py"
    code, count = re.subn(r'(?m)^VERSION = "[0-9.]+"$', f'VERSION = "{version}"', server.read_text("utf8"))
    if count != 1:
        raise ValueError("Expected one server version")
    server.write_text(code, encoding="utf8", newline="\n")

    def stamp(match):
        if match[1] in ("artplayer.min.js", "hls.min.js"):
            return match[0]
        return asset_url(app / "www", match[1], version)

    for page in (app / "www/index.html", app / "www/fn-callback.html"):
        html = re.sub(r'([\w.-]+)\?v=[0-9.]+(?:&rev=[a-f0-9]+)?(?=")', stamp, page.read_text("utf8"))
        page.write_text(html, encoding="utf8", newline="\n")
    # Do not attribute notes from the last release to a new version.
    if not manifest_fields(raw).get("changelog", "").startswith(version + " "):
        raw = re.sub(r'(?m)^changelog=.*$', f'changelog={version} 详见 GitHub Releases。', raw)
        manifest.write_text(raw, encoding="utf8", newline="\n")


def check_source(src):
    fields = manifest_fields((src/"manifest").read_text("utf8"))
    version = fields["version"]
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version) or fields["appname"] != PACKAGE.name:
        raise ValueError("Unexpected version or application name")
    app = src / "app"
    html = (app/"www/index.html").read_text("utf8")
    if (f'VERSION = "{version}"' not in (app/"server.py").read_text("utf8")
            or not fields.get("changelog", "").startswith(version + " ")):
        raise ValueError("Manifest, changelog and service versions must agree")
    for name in ("fruit.svg", "style.css", "browse.css", "catalog.css", "state.js", "inline.js", "orientation.js", "art-bridge.js", "cinema.css", "player.js", "fn-access.js", "app.js"):
        if asset_url(app / "www", name, version) not in html:
            raise ValueError(f"Check asset version for {name}")
    if '"artplayer.min.js?v=5.4.0"' not in html or not all((app/"www"/f).is_file() for f in ("artplayer.min.js","artplayer.LICENSE")):
        raise ValueError("ArtPlayer runtime or license missing")
    if not (app / "fn_access.py").is_file() or not (app / "www/trim-app.mjs").is_file():
        raise ValueError("Missing fnOS permission integration")
    callback = (app / "www/fn-callback.html").read_text("utf8")
    if asset_url(app / "www", "fn-callback.js", version) not in callback:
        raise ValueError("Check fnOS folder authorization callback")
    for group in ("wizard", "config"):
        for path in (src/group).iterdir():
            if path.is_file():
                json.loads(path.read_text("utf8"))
    json.loads((app/"ui/config").read_text("utf8"))
    for path in (src/"cmd").iterdir():
        if path.is_file() and (not path.read_bytes().startswith(b"#!") or b"\r" in path.read_bytes()):
            raise ValueError(f"Expected executable shell script with LF endings: {path.name}")
    return version


def target_names(version, platform="both"):
    targets = PLATFORMS if platform == "both" else (platform,)
    return {key: f"{PACKAGE.name}-{version}-{PLATFORMS[key]}.fpk" for key in targets}


def set_platform(src, platform):
    """Edit the isolated staging copy only."""
    if platform not in PLATFORMS:
        raise ValueError(f"Unsupported fnOS platform: {platform}")
    manifest = src / "manifest"
    text, count = re.subn(r"(?m)^platform[ ]*=.*$", f"platform={platform}", manifest.read_text("utf8"))
    if count != 1:
        raise ValueError("Expected one platform in manifest")
    manifest.write_text(text, encoding="utf8", newline="\n")


def fix_unsigned_modes(fpk):
    """Windows fnpack omits executable bits. Never rewrite a signed archive."""
    fixed = fpk.with_suffix(".tmp")
    with tarfile.open(fpk) as package, tarfile.open(fixed, "w:gz") as output:
        for entry in package:
            entry.mode = 0o755 if entry.isdir() or entry.name.startswith("cmd/") else 0o644
            output.addfile(entry, package.extractfile(entry) if entry.isfile() else None)
    fixed.replace(fpk)


def verify(src, fpk, platform, version):
    with tarfile.open(fpk) as package:
        with tarfile.open(fileobj=io.BytesIO(package.extractfile("app.tgz").read())) as app:
            for path in src.rglob("*"):
                if not path.is_file():
                    continue
                internal = path.is_relative_to(src/"app")
                name = path.relative_to(src/"app" if internal else src).as_posix()
                if not internal and name.startswith("cmd/") and not package.getmember(name).mode & 0o111:
                    raise ValueError(f"Packaged script is not executable: {name}")
                content = (app if internal else package).extractfile(name).read()
                if name == "manifest":
                    # fnpack aligns fields and computes the checksum during packaging.
                    original = manifest_fields(path.read_text("utf8"))
                    built = manifest_fields(content.decode("utf8"))
                    if built.get("platform") != platform or built.get("version") != version:
                        raise ValueError(f"Wrong platform or version in {fpk.name}")
                    if not original.items() <= built.items() or not built.get("checksum"):
                        raise ValueError("Packaged manifest differs")
                elif content != path.read_bytes():
                    raise ValueError(f"File mismatch: {name}")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--nosign", action="store_true", help="unsigned local installation only")
    cli.add_argument("--platform", choices=("both", *PLATFORMS), default="both",
                     help="target fnOS platform: x86 (x86_64), arm (ARM64) or both (default)")
    cli.add_argument("--overwrite", action="store_true", help="explicitly replace an existing build of the same version")
    cli.add_argument("--out", type=Path, help="output directory (default: dist/release or dist/local)")
    args = cli.parse_args()
    if args.out is None:
        args.out = ROOT.parent / "dist" / ("local" if args.nosign else "release")
    binary = shutil.which("fnpack")
    local = ROOT.parent / "_build_tools/fnpack.exe"
    if not binary and local.is_file() and os.name == "nt":
        binary = str(local)
    if not binary:
        cli.error("fnpack not found")
    args.out.mkdir(parents=True, exist_ok=True)
    version = manifest_version((PACKAGE / "manifest").read_text("utf8"))
    targets = target_names(version, args.platform)
    for name in targets.values():
        if not args.overwrite and any((args.out / (name + suffix)).exists() for suffix in ("", ".sha256")):
            cli.error(f"{name} 或校验文件已存在，请先升级版本号。如需重建同一版本，使用 --overwrite。")
    with tempfile.TemporaryDirectory(dir=args.out.resolve()) as tmp:
        common = shutil.copytree(PACKAGE, Path(tmp) / "common",
                                 ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", ".DS_Store"))
        prepare_version(common)
        prepare_icons(common)
        prepare_modules(common)
        check_source(common)
        cmd = [binary, "build", "-d", PACKAGE.name]
        if args.nosign:
            cmd.append("--nosign")
        for platform, name in targets.items():
            work = Path(tmp) / platform
            src = shutil.copytree(common, work / PACKAGE.name)
            set_platform(src, platform)
            subprocess.run(cmd, cwd=work, check=True)
            built = work / (PACKAGE.name + ".fpk")
            if args.nosign and os.name == "nt":
                fix_unsigned_modes(built)
            verify(src, built, platform, version)
            built.rename(Path(tmp) / name)
        # Verify every requested package before publishing any of them.
        for name in targets.values():
            built, dest = Path(tmp) / name, args.out / name
            digest = hashlib.sha256(built.read_bytes()).hexdigest()
            # Copy beside the target to inherit its directory ACL on Windows.
            staged = args.out / f".{name}.{uuid.uuid4().hex}.tmp"
            try:
                with built.open("rb") as source, staged.open("xb") as target:
                    shutil.copyfileobj(source, target)
                staged.replace(dest)
            finally:
                staged.unlink(missing_ok=True)
            dest.with_suffix(".fpk.sha256").write_text(f"{digest}  {name}\n", encoding="ascii", newline="\n")
            print(dest.resolve(), digest)


if __name__ == "__main__":
    main()
