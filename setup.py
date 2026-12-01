import os
import sys
from pathlib import Path

from setuptools import Extension, setup

root = Path(__file__).resolve().parent
# 两个冻结入口共享源码与检查工具，冻结器不会执行运行时的sys.path调整。
sys.path[:0] = [str(root / "src"), str(root / "tools")]

compile_args = (["/fp:strict", "/utf-8"] if os.name == "nt"
                else ["-fno-fast-math", "-ffp-contract=off"])
convex_sources = [
    "BulletCollision/CollisionShapes/btSphereShape.cpp",
    "BulletCollision/CollisionShapes/btCollisionShape.cpp",
    "BulletCollision/CollisionShapes/btConvexShape.cpp",
    "BulletCollision/CollisionShapes/btConvexInternalShape.cpp",
    "BulletCollision/NarrowPhaseCollision/btContinuousConvexCollision.cpp",
    "BulletCollision/NarrowPhaseCollision/btConvexCast.cpp",
    "BulletCollision/NarrowPhaseCollision/btGjkPairDetector.cpp",
    "BulletCollision/NarrowPhaseCollision/btGjkEpa2.cpp",
    "BulletCollision/NarrowPhaseCollision/btGjkEpaPenetrationDepthSolver.cpp",
    "BulletCollision/NarrowPhaseCollision/btVoronoiSimplexSolver.cpp",
    "LinearMath/btAlignedAllocator.cpp",
    "LinearMath/btVector3.cpp",
]

setup(
    name="coastaldrive",
    version="0.9.0.dev2026101701",
    package_dir={"": "src"},
    ext_modules=[
        Extension("physics_packet_kernels", ["src/physics_packet_kernels.c"], extra_compile_args=compile_args),
        Extension("mechanical_kernels", ["src/mechanical_kernels.c"],
                  depends=["src/joint_iteration.h", "src/joint_iteration_helpers.h", "src/joint_contact_api.h",
                           "src/joint_mechanical_prepare.h", "src/drivetrain_prepare.h", "src/native_solve_runtime.h",
                           "src/lab_joint_native.h", "src/lab_normal_native.h", "src/pacejka52_native.h", "src/course_m2_kernels.h"],
                  extra_compile_args=compile_args),
        Extension("wheel_contact_kernels", ["src/wheel_contact_kernels.c"],
                  depends=["src/wheel_convex_distance.h", "src/joint_contact_impl.h", "src/joint_contact_api.h",
                           "src/native_solve_runtime.h", "src/static_support_read.h", "src/vehicle_controls_native.h",
                           "src/tire_publish.h", "src/tire_prepare.h", "src/suspension_query_batch.h", "src/suspension_prepare.h",
                           "src/lab_contact_native.h"],
                  extra_compile_args=compile_args),
        Extension("convex_cast_kernels", ["src/convex_cast_kernels.cpp", *["vendor/bullet-2.84/"+name for name in convex_sources]],
                  include_dirs=["vendor/bullet-2.84"], extra_compile_args=compile_args, language="c++"),
        Extension("radial_contact_kernels", ["src/radial_contact_kernels.cpp","src/radial_contact_vendor.cpp"],
                  include_dirs=["vendor/bullet-2.84","vendor/bullet-2.84/BulletCollision/NarrowPhaseCollision"],
                  define_macros=[("BT_USE_DOUBLE_PRECISION","1")],depends=["src/radial_gjk_epa.cpp"],
                  extra_compile_args=compile_args,language="c++"),
    ],
    options={
        "build_apps": {
            "gui_apps": {"coastaldrive": "src/main.py"},
            "console_apps": {"coastaldrive-check": "tools/release_check.py"},
            "icons": {"coastaldrive": ["assets/game/ui/coastal-drive.ico"]},
            "platforms": ["win_amd64"],
            "log_filename": "$USER_APPDATA/CoastalDrive/coastaldrive.log",
            "log_append": False,
            "include_patterns": [
                "assets/game/**/*.glb",
                "assets/game/**/*.bam",
                "assets/game/**/*.env",
                "assets/game/**/*.txo.pz",
                "assets/game/**/*.hdr",
                "assets/game/**/*.png",
                "assets/game/**/*.npz",
                "assets/game/**/*.ico",
                "assets/game/**/*.ttf",
                "assets/game/**/*.otf",
                "assets/game/ui/fonts/*OFL.txt",
                "assets/game/ui/fonts/OFL-*.txt",
                "assets/game/**/*.jpg",
                "assets/game/**/*.wav",
                "assets/game/**/*.json",
                "assets/game/environment/shaders/*.vert",
                "assets/game/environment/shaders/*.frag",
                "assets/game/environment/shaders/*.glsl",
                "assets/game/environment/career-coast/water.vert",
                "assets/game/environment/career-coast/water.frag",
                "assets/game/expressway/shaders/*.frag",
                "assets/game/expressway/shaders/*.vert",
                "assets/game/expressway/shaders/*.glsl",
                "assets/game/shaders/*.glsl",
                "assets/game/**/License.txt",
                "assets/game/**/*.txt",
                "assets/game/**/*.md",
                "licenses/CPython-LICENSE.txt",
                "licenses/Bullet-LICENSE.txt",
            ],
            "plugins": ["pandagl", "p3openal_audio"],
            "include_modules": {"*": [
                "physics_packet_kernels",
                "mechanical_kernels",
                "wheel_contact_kernels",
                "convex_cast_kernels",
                "radial_contact_kernels",
                "multiprocessing.spawn",
                "multiprocessing.popen_spawn_win32",
                "multiprocessing.shared_memory",
                "multiprocessing.reduction",
                "multiprocessing.resource_tracker",
                "_multiprocessing",
                "_winapi",
                "ctypes._layout",  # Python 3.14 的 _ctypes 扩展在运行时导入。
                "numpy._core._exceptions",
                "direct.gui.DirectGui",
                "direct.gui.DirectGuiBase",
                "direct.showbase.ShowBase",
            ]},
        }
    },
)
