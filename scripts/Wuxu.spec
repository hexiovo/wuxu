from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, copy_metadata
from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct, VSVersionInfo,
)

project = Path(SPECPATH).parent
namespace = {}
exec((project / "wuxu" / "__init__.py").read_text(encoding="utf-8"), namespace)
version = namespace["VERSION"]
number = (*map(int, version.split(".")), 0)
assets = project / "wuxu" / "web"
icon = str(assets / "wuxu.ico")
data = [(str(assets), "wuxu/web")]
data += collect_data_files("rapidocr_onnxruntime") + collect_data_files("tzdata") + copy_metadata("mcp")

analysis = Analysis(
    [str(project / "main.py")],
    pathex=[str(project)],
    binaries=collect_dynamic_libs("onnxruntime"),
    datas=data,
    hiddenimports=["win32timezone"],
    excludes=["matplotlib", "scipy"],
)
pyz = PYZ(analysis.pure)


def executable(name, console):
    info = VSVersionInfo(
        ffi=FixedFileInfo(filevers=number, prodvers=number),
        kids=[
            StringFileInfo([StringTable("080404b0", [
                StringStruct("CompanyName", "物序"),
                StringStruct("FileDescription", "物序 · 购物工作台" if not console else "物序 · 本机服务与 MCP"),
                StringStruct("FileVersion", version),
                StringStruct("InternalName", name),
                StringStruct("OriginalFilename", name + ".exe"),
                StringStruct("ProductName", "物序"),
                StringStruct("ProductVersion", version),
            ])]),
            VarFileInfo([VarStruct("Translation", [0x0804, 1200])]),
        ],
    )
    return EXE(
        pyz, analysis.scripts, [], exclude_binaries=True, name=name, console=console,
        hide_console="hide-early" if console else None, icon=icon, version=info, upx=False,
    )


cli = executable("Wuxu", True)
desktop = executable("Wuxu-Desktop", False)
bundle = COLLECT(cli, desktop, analysis.binaries, analysis.datas, upx=False, name="Wuxu")
