"""Build the x64 C++20 libraries with MSVC."""
import os
from pathlib import Path
from shutil import which
import subprocess

from setuptools._distutils.compilers.C.msvc import _get_vc_env

HERE = Path(__file__).resolve().parent


def build(source):
    env = os.environ.copy()
    env.update({key.upper(): value for key, value in _get_vc_env("x86_amd64").items()})
    compiler = which("cl.exe", path=env["PATH"])
    if compiler is None:
        raise RuntimeError("MSVC cl.exe was not found")
    target = Path(source).stem
    subprocess.run(
        [compiler, "/nologo", "/std:c++20", "/O2", "/arch:AVX2", "/GL", "/MD", "/EHsc", "/DNDEBUG",
         "/utf-8", "/fp:precise", "/fp:contract", "/DLAB_HARDWARE_FMA", "/DLAB_HARDWARE_SQRT", "/LD",
         f"/Fo:{target}.obj", f"/Fe:{target}.dll", source, "/link", "/LTCG"],
        cwd=HERE, env=env, check=True,
    )


if __name__ == "__main__":
    build("fast_kernel.cpp")
    build("fast_engine.cpp")
    build("fast_game_engine.cpp")
