"""Build Google's 2.6.0 protoc in the local tool cache from the pinned public release.

On Windows, where the release's configure script cannot run, the release's own prebuilt
compiler (protoc-2.6.0-win32.zip, also checksum-pinned) is used instead.
"""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
from tempfile import TemporaryDirectory
from urllib.request import urlopen
import zipfile

URL = "https://github.com/protocolbuffers/protobuf/releases/download/v2.6.0/protobuf-2.6.0.tar.bz2"
SHA256 = "0a2f8533b2e0587a2b4efce0c4c8aea21bbfae1c41c466634d958dedf580f6aa"
WIN32_URL = "https://github.com/protocolbuffers/protobuf/releases/download/v2.6.0/protoc-2.6.0-win32.zip"
WIN32_SHA256 = "ac837f5543ff5c318bb93d0306d12eecf1fba90001d9d6409aa18057bc6443da"
WINDOWS = os.name == "nt"
# The cached compiler's name under build/game-tools.
NAME = "protoc-2.6.0.exe" if WINDOWS else "protoc-2.6.0"


def download(url, path, what):
    print(f"Downloading the public protobuf 2.6.0 {what} ...", flush=True)
    with urlopen(url, timeout=45) as response, path.open("wb") as output:
        shutil.copyfileobj(response, output)


def build_protoc(build, archive=None):
    destination = build / "game-tools" / NAME
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.is_file():
        return str(destination)
    with TemporaryDirectory(dir=destination.parent) as temp:
        work = Path(temp)
        if WINDOWS:
            binary = work / "protoc.exe"
            if archive is None:
                archive = work / "protoc-win32.zip"
                download(WIN32_URL, archive, "compiler for Windows")
            if hashlib.sha256(Path(archive).read_bytes()).hexdigest() != WIN32_SHA256:
                raise ValueError("unexpected checksum for the protoc 2.6.0 win32 release archive")
            with zipfile.ZipFile(archive) as z:
                binary.write_bytes(z.read("protoc.exe"))
        else:
            if archive is None:
                archive = work / "release.tar.bz2"
                download(URL, archive, "compiler source")
            if hashlib.sha256(Path(archive).read_bytes()).hexdigest() != SHA256:
                raise ValueError("unexpected checksum for the protobuf 2.6.0 release archive")
            # Only extract the exact, checksum-pinned upstream distribution.
            with tarfile.open(archive, "r:bz2") as tar:
                if hasattr(tarfile, "data_filter"):
                    tar.extractall(work, filter="data")
                else:
                    tar.extractall(work)
            source = work / "protobuf-2.6.0"
            env = {**os.environ, "CXXFLAGS": "-O2 -std=c++11"}
            subprocess.run(["./configure", "--disable-shared"], cwd=source, env=env, check=True)
            subprocess.run(["make", "-C", "src", "-j4", "protoc"], cwd=source, env=env, check=True)
            binary = source / "src/protoc"
        if subprocess.check_output([binary, "--version"], text=True).strip() != "libprotoc 2.6.0":
            raise ValueError("the compiler returned an unexpected version")
        binary.replace(destination)
    return str(destination)
