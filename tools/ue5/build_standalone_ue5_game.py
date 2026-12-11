"""一键构建 CoastalDrive UE5 独立可运行版（无需安装 UE5 编辑器，也无需安装 Python/Panda3D）。

执行两项工作：
1. 构建自包含 120 Hz 物理与玩法内核目录（嵌入式 Python 3.14 + 精简 Panda3D Core/Bullet/OpenAL + NumPy + CoastalDrive src + 原生 C/C++ 内核 + 音频与车型配置资产）；
2. 调用 UE 5.8 RunUAT BuildCookRun 将仓库内 ue5/ 工程打包为独立 Win64 游戏，并将自包含 Sim 内核植入最终游戏目录 Binaries/Sim/。
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
UE5_DIR = Path(os.environ.get("COASTAL_UE5_DIR", str(REPO_ROOT / "ue5")))
UE5_PROJECT = UE5_DIR / "CoastalCareerUE.uproject"
UE5_ENV_VARS = ("COASTAL_UE5_ROOT", "UE5_ROOT", "UNREAL_ENGINE_ROOT")
UE5_CANDIDATE_DIRS = (
    Path(r"C:\Program Files\Epic Games\UE_5.8"),
    Path(r"D:\UE_5.8"),
    Path(r"D:\Program Files\Epic Games\UE_5.8"),
)
PACKAGED_DIR = UE5_DIR / "Packaged"
SIM_STAGING_DIR = UE5_DIR / "SimBundle"


def resolve_ue5_root(cli_ue_root: str | None = None) -> Path:
    """按 CLI 参数 -> 环境变量 -> 常见本机安装路径解析 UE5 根目录。"""
    if cli_ue_root:
        return Path(cli_ue_root).expanduser()
    for var in UE5_ENV_VARS:
        val = os.environ.get(var, "").strip()
        if val:
            return Path(val).expanduser()
    for candidate in UE5_CANDIDATE_DIRS:
        if (candidate / "Engine" / "Build" / "BatchFiles" / "RunUAT.bat").is_file():
            return candidate
    return UE5_CANDIDATE_DIRS[0]

FAST_SOLVER_RUNTIME_FILES = (
    "fast_game_engine.dll",
    "fast_engine.dll",
    "fast_kernel.dll",
    "fast_solver.py",
    "fast_iso_profile.py",
)

# Panda3D 无头物理 + OpenAL 音频最小运行集（剔除 OpenGL/DX9/CG/FFmpeg/FMOD 等冗余渲染库）
PANDA3D_KEEP_FILES = {
    "__init__.py",
    "dtoolconfig.py",
    "cg.dll",
    "core.cp314-win_amd64.pyd",
    "bullet.cp314-win_amd64.pyd",
    "interrogatedb.cp314-win_amd64.pyd",
    "libpanda.dll",
    "libpandaexpress.dll",
    "libpandabullet.dll",
    "libp3dtool.dll",
    "libp3dtoolconfig.dll",
    "libp3interrogatedb.dll",
    "libp3openal_audio.dll",
    "MSVCP140.dll",
    "api-ms-win-crt-multibyte-l1-1-0.dll",
    "api-ms-win-crt-utility-l1-1-0.dll",
}

STDLIB_SKIP_DIRS = {
    "__pycache__",
    "test",
    "tests",
    "idlelib",
    "tkinter",
    "turtledemo",
    "ensurepip",
    "venv",
    "pydoc_data",
    "lib2to3",
}

SRC_SKIP_DIRS = {"__pycache__", "ui", "environment"}
SRC_SKIP_FILES = {
    "scene.py", "application.py", "lab_application.py", "lab_scene.py", "main.py",
    "ai/ppo_training.py", "ai/live_evolution.py", "ai/highway_env.py", "ai/evolution_scenarios.py", "ai/xray.py",
    "ads/gym_env.py", "ads/lab_registry.py", "ads/lab_service.py", "ads/vision_e2e.py",
}


def _ignore_sim_source(folder: str, names: list[str]) -> set[str]:
    relative = Path(folder).relative_to(REPO_ROOT / "src")
    return {
        name for name in names
        if name in SRC_SKIP_DIRS or name.endswith(".pyc") or (relative / name).as_posix() in SRC_SKIP_FILES
    }


def _ignore_pycache(_src: str, names: list[str]) -> set[str]:
    return {n for n in names if n == "__pycache__" or n.endswith(".pyc")}


def build_sim_bundle(target_dir: Path) -> None:
    """构建 100% 脱离本机 Python/venv 的自包含 Sim 运行时目录。"""
    print(f"[1/3] Building self-contained 120 Hz Sim runtime -> {target_dir}")
    if target_dir.exists():
        shutil.rmtree(target_dir)
    py_dir = target_dir / "python"
    site_dir = py_dir / "site-packages"
    py_dir.mkdir(parents=True, exist_ok=True)
    site_dir.mkdir(parents=True, exist_ok=True)

    base_prefix = Path(sys.base_prefix)
    venv_site = Path(sys.prefix) / "Lib" / "site-packages"

    # 1) 嵌入式 Python 3.14 二进制与 DLL
    for name in (
        "python.exe",
        "pythonw.exe",
        "python3.dll",
        "python314.dll",
        "vcruntime140.dll",
        "vcruntime140_1.dll",
    ):
        src = base_prefix / name
        if src.is_file():
            shutil.copy2(src, py_dir / name)

    # 2) Python DLLs（跳过 tkinter/tcl）
    dlls_dst = py_dir / "DLLs"
    dlls_dst.mkdir(parents=True, exist_ok=True)
    for item in (base_prefix / "DLLs").iterdir():
        low = item.name.lower()
        if item.is_file() and not low.startswith(("_tkinter", "tcl", "tk", "zlib1")) and not low.endswith(".ico"):
            shutil.copy2(item, dlls_dst / item.name)

    # 3) Python 标准库 Lib（精简体积，剔除测试与 GUI）
    lib_src = base_prefix / "Lib"
    lib_dst = py_dir / "Lib"
    lib_dst.mkdir(parents=True, exist_ok=True)
    for item in lib_src.iterdir():
        if item.name in STDLIB_SKIP_DIRS or item.name == "site-packages":
            continue
        dst = lib_dst / item.name
        if item.is_dir():
            shutil.copytree(item, dst, ignore=_ignore_pycache)
        elif item.is_file() and not item.name.endswith(".pyc"):
            shutil.copy2(item, dst)

    # 4) 精简 Panda3D（仅 Core + Bullet + OpenAL 音频）
    p3d_src = venv_site / "panda3d"
    p3d_dst = site_dir / "panda3d"
    p3d_dst.mkdir(parents=True, exist_ok=True)
    for fname in PANDA3D_KEEP_FILES:
        src = p3d_src / fname
        if src.is_file():
            shutil.copy2(src, p3d_dst / fname)
    if (p3d_src / "etc").is_dir():
        shutil.copytree(p3d_src / "etc", p3d_dst / "etc")

    # 5) NumPy（剔除 tests）
    def _ignore_numpy(_src: str, names: list[str]) -> set[str]:
        return {n for n in names if n in ("__pycache__", "tests", "testing", "doc") or n.endswith(".pyc")}

    shutil.copytree(venv_site / "numpy", site_dir / "numpy", ignore=_ignore_numpy)
    numpy_libs = venv_site / "numpy.libs"
    if numpy_libs.is_dir():
        shutil.copytree(numpy_libs, site_dir / "numpy.libs")

    # 6) 写隔离路径文件 python314._pth（彻底隔离宿主环境，在无 Python 电脑上零冲突）
    (py_dir / "python314._pth").write_text(
        ".\nLib\nDLLs\nsite-packages\n..\n../src\nimport site\n",
        encoding="utf-8",
    )

    # 7) 复制 CoastalDrive 权威源码 + 5 个原生 C/C++ .pyd 内核
    src_dst = target_dir / "src"
    src_dst.mkdir(parents=True, exist_ok=True)
    for item in (REPO_ROOT / "src").iterdir():
        if item.name in SRC_SKIP_DIRS or item.name in SRC_SKIP_FILES:
            continue
        if item.is_dir():
            shutil.copytree(item, src_dst / item.name, ignore=_ignore_sim_source)
        elif item.is_file() and item.suffix in (".py", ".pyd"):
            shutil.copy2(item, src_dst / item.name)

    # 7b) 复制纯 C++20 高速游戏与试验台求解器运行时 DLL 与 ctypes 封装
    native_src = REPO_ROOT / "native" / "fast_solver"
    native_dst = target_dir / "native" / "fast_solver"
    native_dst.mkdir(parents=True, exist_ok=True)
    for fname in FAST_SOLVER_RUNTIME_FILES:
        src_file = native_src / fname
        if src_file.is_file():
            shutil.copy2(src_file, native_dst / fname)
    if not (native_dst / "fast_game_engine.dll").is_file():
        raise FileNotFoundError(
            f"缺少 {native_src / 'fast_game_engine.dll'}，请先运行 .venv\\Scripts\\python.exe native\\fast_solver\\build.py"
        )

    # 8) 复制运行时必需数据资产（全部音频 WAV/JSON + 车辆配置 JSON + 规则与纯 NumPy AI 权重）
    for sub in ("audio", "vehicle-configs", "rules", "ai", "driving-systems"):
        src_sub = REPO_ROOT / "assets" / "game" / sub
        if src_sub.is_dir():
            shutil.copytree(src_sub, target_dir / "assets" / "game" / sub)

    # 9) 复制 UE5 后台宿主入口脚本
    shutil.copy2(REPO_ROOT / "tools" / "ue5" / "ue5_game_host.py", target_dir / "ue5_game_host.py")

    total_bytes = sum(p.stat().st_size for p in target_dir.rglob("*") if p.is_file())
    print(f"  [SimBundle] Ready: {total_bytes / (1024 * 1024):.1f} MB")


def verify_sim_bundle_isolated(target_dir: Path) -> None:
    """在清空 PATH/PYTHONPATH 的隔离环境中验证 SimBundle 零宿主依赖可启动。"""
    print("[2/3] Verifying SimBundle in isolated clean-PC environment...")
    py_exe = target_dir / "python" / "python.exe"
    env = {
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", r"C:\Windows"),
        "WINDIR": os.environ.get("WINDIR", r"C:\Windows"),
        "TEMP": os.environ.get("TEMP", str(target_dir)),
        "TMP": os.environ.get("TMP", str(target_dir)),
        "LOCALAPPDATA": os.environ.get("LOCALAPPDATA", str(target_dir)),
        "USERPROFILE": os.environ.get("USERPROFILE", str(target_dir)),
        "PATH": r"C:\Windows\System32;C:\Windows",
        "PYTHONNOUSERSITE": "1",
    }
    check_code = (
        "import json, math, socket, sys, tempfile, threading, time, numpy, panda3d.core, wheel_contact_kernels\n"
        "from pathlib import Path\n"
        "import ue5_game_host\n"
        "from importlib.util import find_spec\n"
        "from driving_systems.catalog import StrategyCatalog\n"
        "from driving_systems.profile import PRESETS\n"
        "from driving_systems.runtime import DrivingSystemRuntime\n"
        "for name in ('torch', 'stable_baselines3', 'gymnasium', 'scipy', 'ai.highway_env', 'ads.gym_env'):\n"
        "    assert find_spec(name) is None and name not in sys.modules, name\n"
        "catalog = StrategyCatalog(published_dir=Path('isolation-test-empty-catalog'))\n"
        "assert all(entry.compatible for entry in catalog.strategies.values()), catalog.to_dict()\n"
        "from game_fast_backend import fast_game_backend_available\n"
        "from panda3d.core import AudioManager\n"
        "from race import GameMode\n"
        "from session import Session\n"
        "assert fast_game_backend_available(), 'fast_game_engine.dll unavailable in SimBundle'\n"
        "am = AudioManager.createAudioManager()\n"
        "assert am.isValid(), 'OpenAL invalid'\n"
        "from types import SimpleNamespace\n"
        "from audio.music import MusicAudio, STATIONS\n"
        "from paths import resource_root\n"
        "music = MusicAudio(SimpleNamespace(musicManager=am), resource_root() / 'assets/game/audio', station=1)\n"
        "assert len(STATIONS) == 7 and len(music.tracks) == 25, f'music mismatch: {len(STATIONS)} / {len(music.tracks)}'\n"
        "assert all(t.length() > 45.0 for t in music.tracks), 'music track failed to decode in SimBundle'\n"
        "from audio.ambient import AmbientAudio\n"
        "from audio.vehicle_fx import VehicleFxAudio\n"
        "loader_stub = SimpleNamespace(loader=SimpleNamespace(loadSfx=lambda p, positional=False: am.getSound(p, positional)))\n"
        "amb = AmbientAudio(loader_stub, resource_root() / 'assets/game/audio')\n"
        "vfx = VehicleFxAudio(loader_stub, resource_root() / 'assets/game/audio')\n"
        "assert len(amb.sounds) == 5 and all(s.length() > 2.0 for s in amb.sounds.values()), 'ambient decode fail'\n"
        "assert len(vfx.whooshes) == 3 and vfx.car_horn is not None and vfx.gear_shift is not None, 'sfx decode fail'\n"
        "am.shutdown()\n"
        "assert len(ue5_game_host.UE5_MAPS) == 3, f'expected 3 flagship maps, got {len(ue5_game_host.UE5_MAPS)}'\n"
        "assert len(ue5_game_host.EVENTS) == 9, f'expected 9 flagship career events, got {len(ue5_game_host.EVENTS)}'\n"
        "for m in ue5_game_host.UE5_MAPS:\n"
        "    s = Session(m.seed, track=m.track, road_shape=m.road_shape, physics_workers=0, independent_clock=False, physics_backend='fast_cpp')\n"
        "    assert s.physics_backend == 'fast_cpp'\n"
        "    s.start(m.seed, countdown=False, mode=GameMode.FREE_DRIVE, track=m.track, traffic_count=(None if m.is_endless else 0))\n"
        "    from vehicle_state import Control, FIXED_DT\n"
        "    runtime = DrivingSystemRuntime(PRESETS['ai_cruise'], catalog)\n"
        "    runtime.bind(s.simulation, vehicle_id='gr86-2022-premium-6mt', map_id=m.id, ai_allowed=True)\n"
        "    assert runtime.ai_ready and runtime.toggle_ai(), runtime.status()\n"
        "    command = runtime.step(Control(), FIXED_DT)\n"
        "    assert runtime.takeover.state == 'BLENDING_TO_AI' and command.throttle > 0, runtime.status()\n"
        "    t0 = time.perf_counter()\n"
        "    for _ in range(30):\n"
        "        s.tick()\n"
        "    ms_per_tick = (time.perf_counter() - t0) * 1000.0 / 30.0\n"
        "    p = s.current.player.position\n"
        "    assert all(math.isfinite(v) for v in p), f'non-finite pos on {m.id}: {p}'\n"
        "    diag = s.current.solver_diagnostics\n"
        "    assert diag.substep_count >= 30, f'solver diagnostics missing on {m.id}: {diag}'\n"
        "    assert diag.emergency_damped_count == 0, f'unexpected emergency damping on {m.id}: {diag}'\n"
        "    if m.is_endless:\n"
        "        assert len(s.current.traffic) == 12, f'expected 12 traffic cars on {m.id}, got {len(s.current.traffic)}'\n"
        "    else:\n"
        "        assert len(s.current.traffic) == 0, f'expected 0 traffic on {m.id}, got {len(s.current.traffic)}'\n"
        "        tick_before = s.current.tick\n"
        "        assert s.simulation.recover_player() is True\n"
        "        assert s.simulation.snapshot().tick == tick_before\n"
        "    print(f'  [OK] {m.id:20s} backend=fast_cpp  {ms_per_tick:.3f} ms/tick  traffic={len(s.current.traffic)}  emerg={diag.emergency_damped_count}')\n"
        "    s.close()\n"
        "with tempfile.TemporaryDirectory() as tmp:\n"
        "    tmp_root = Path(tmp)\n"
        "    ue5_game_host.user_data = lambda: tmp_root\n"
        "    ue5_game_host.workspace_vehicle_path = lambda: tmp_root / 'workspace-vehicle.json'\n"
        "    client = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)\n"
        "    client.bind(('127.0.0.1', 0))\n"
        "    client.settimeout(3.0)\n"
        "    host = ue5_game_host.UE5GameHost(ue_port=client.getsockname()[1], disable_audio=True, physics_backend='fast_cpp')\n"
        "    th = threading.Thread(target=host.run, daemon=True)\n"
        "    th.start()\n"
        "    got_state = got_snap = False\n"
        "    try:\n"
        "        client.sendto(b'CMD 1 {\"op\":\"sync_state\"}\\n', ('127.0.0.1', host.sim_port))\n"
        "        deadline = time.perf_counter() + 4.0\n"
        "        while time.perf_counter() < deadline and not (got_state and got_snap):\n"
        "            raw, _ = client.recvfrom(65536)\n"
        "            line = raw.decode('utf-8', errors='replace').strip()\n"
        "            if line.startswith('STATE '):\n"
        "                st = json.loads(line[6:])\n"
        "                assert len(st['maps']) == len(ue5_game_host.UE5_MAPS) and len(st['cars']) == 8\n"
        "                got_state = True\n"
        "            elif line.startswith('SNAP '):\n"
        "                assert len(line.split()) >= 40\n"
        "                got_snap = True\n"
        "        assert got_state and got_snap, f'UDP smoke incomplete: state={got_state}, snap={got_snap}'\n"
        "        client.sendto(b'CMD 2 {\"op\":\"quit\"}\\n', ('127.0.0.1', host.sim_port))\n"
        "        th.join(timeout=3.0)\n"
        "        assert not th.is_alive(), 'UE5GameHost did not exit on quit'\n"
        "    finally:\n"
        "        client.close()\n"
        "print('ISOLATED_SIM_OK', sys.executable, len(ue5_game_host.GARAGE_CARS), len(ue5_game_host.UE5_MAPS))\n"
    )
    proc = subprocess.run(
        [str(py_exe), "-c", check_code],
        cwd=str(target_dir),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0 or "ISOLATED_SIM_OK" not in proc.stdout:
        raise RuntimeError(f"隔离环境校验失败:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
    print(" ", proc.stdout.strip())


def resolve_packaged_output_dir(packaged_dir: Path = PACKAGED_DIR) -> Path:
    """统一解析 UE5 打包输出目录（优先 Windows，兼容 WindowsNoEditor），并校验主程序存在。"""
    for name in ("Windows", "WindowsNoEditor"):
        candidate = packaged_dir / name
        if (candidate / "CoastalCareerUE.exe").is_file():
            return candidate
    raise FileNotFoundError(f"未在 {packaged_dir} 中找到包含 CoastalCareerUE.exe 的打包输出目录")


def package_ue5(config: str, ue5_root: Path) -> Path:
    """调用 UE 5.8 RunUAT 打包独立 Win64 游戏（不含编辑器依赖）。"""
    print(f"[3/3] Packaging UE5 standalone Win64 game ({config}) using {ue5_root} -> {PACKAGED_DIR}")
    run_uat = ue5_root / "Engine" / "Build" / "BatchFiles" / "RunUAT.bat"
    if not run_uat.is_file():
        raise FileNotFoundError(
            f"未找到 UE5 RunUAT.bat: {run_uat}。请通过 --ue-root 参数或环境变量 "
            f"{'/'.join(UE5_ENV_VARS)} 指定本机 Unreal Engine 安装目录。"
        )

    cmd = [
        str(run_uat),
        "BuildCookRun",
        f"-project={UE5_PROJECT}",
        "-noP4",
        "-platform=Win64",
        f"-clientconfig={config}",
        "-cook",
        # NullRHI Cook 只编译着色器，运行版仍保留原有加载与预热设置。
        "-AdditionalCookerOptions=-ini:Engine:[ConsoleVariables]:r.CreateShadersOnLoad=0",
        "-build",
        "-stage",
        "-pak",
        "-archive",
        f"-archivedirectory={PACKAGED_DIR}",
        "-utf8output",
    ]
    proc = subprocess.run(cmd, cwd=str(UE5_PROJECT.parent), check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"RunUAT BuildCookRun 失败，退出码 {proc.returncode}")

    return resolve_packaged_output_dir(PACKAGED_DIR)


def embed_sim_into_packaged(win_dir: Path, sim_staging: Path) -> Path:
    """将自包含 Sim 内核植入打包后游戏目录，生成最终双击即玩交付目录。"""
    dest_sim = win_dir / "CoastalCareerUE" / "Binaries" / "Sim"
    if dest_sim.exists():
        shutil.rmtree(dest_sim)
    shutil.copytree(sim_staging, dest_sim)

    launcher = win_dir / "启动 CoastalDrive (UE5独立版).cmd"
    launcher.write_text(
        '@echo off\r\n'
        'cd /d "%~dp0"\r\n'
        'start "" "%~dp0CoastalCareerUE.exe" -ResX=1600 -ResY=900 -windowed\r\n',
        encoding="gbk",
    )
    print(f"[Done] Standalone UE5 game ready at: {win_dir}")
    print(f"       Executable: {win_dir / 'CoastalCareerUE.exe'}")
    print(f"       Embedded Sim: {dest_sim}")
    return win_dir


def main() -> None:
    parser = argparse.ArgumentParser(description="构建并打包 CoastalDrive UE5 独立运行版")
    parser.add_argument("--config", choices=("Development", "Shipping"), default="Shipping", help="UE5 打包配置")
    parser.add_argument(
        "--ue-root",
        default=None,
        help="Unreal Engine 安装根目录（未指定时依次读取 COASTAL_UE5_ROOT / UE5_ROOT / UNREAL_ENGINE_ROOT 与常见安装路径）",
    )
    parser.add_argument("--sim-only", action="store_true", help="仅构建并校验自包含 Sim 运行时，不调用 RunUAT")
    parser.add_argument("--embed-only", action="store_true", help="跳过 RunUAT，仅将 Sim 植入既有打包目录")
    args = parser.parse_args()

    build_sim_bundle(SIM_STAGING_DIR)
    verify_sim_bundle_isolated(SIM_STAGING_DIR)

    if args.sim_only:
        return

    if args.embed_only:
        win_dir = resolve_packaged_output_dir(PACKAGED_DIR)
    else:
        ue5_root = resolve_ue5_root(args.ue_root)
        win_dir = package_ue5(args.config, ue5_root)
    embed_sim_into_packaged(win_dir, SIM_STAGING_DIR)


if __name__ == "__main__":
    main()
