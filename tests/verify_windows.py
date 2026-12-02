"""Windows distribution smoke test. Optional CuteDuck bridge imports its actual client."""

import argparse
import asyncio
import base64
import io
import json
import os
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import patch
import subprocess
import sys
import tempfile

from PIL import Image, ImageDraw, ImageFont
import win32api
import win32con
import win32crypt
import win32event

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))


async def transport_probe(exe, args, work, env, cuteduck):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    params = StdioServerParameters(
        command=exe, args=args + ["mcp"], cwd=str(work), env=env
    )

    async def run(name, a):
        async with stdio_client(params) as streams, ClientSession(*streams) as session:
            await session.initialize()
            response = await session.call_tool("wuxu_" + name, a)
            assert response.structuredContent, response
            return response.structuredContent

    if cuteduck:
        sys.path.insert(0, str(cuteduck / "src"))
        from cuteduck.runtime_tools.bridge import McpBridge

        bridge = McpBridge()

        async def read(session, tools):
            assert len(tools) == 32
            r = await session.call_tool("wuxu_get_capabilities", {})
            return r.structuredContent

        r = await bridge.run(
            "wuxu",
            command=exe,
            args=args + ["mcp"],
            cwd=work,
            env=env,
            roots=[],
            action=read,
        )
        await bridge.close()
        assert r["ready"] and Path(r["database"]).parent == Path(
            env["WUXU_TEST_DATA_DIR"]
        ), r
        print("CuteDuck McpBridge: 32 tools and ready", flush=True)
    saved = await run(
        "capture",
        {
            "intent": "shopping",
            "request_id": "windows-shopping",
            "text": "七号电池十二节",
        },
    )
    needed = await run(
        "list_shopping", {"status": "planned", "fulfilled_status": "open"}
    )
    assert needed["items"][0]["id"] == saved["items"][0]["id"]
    assert (needed["items"][0]["name"], needed["items"][0]["remaining"]) == (
        "七号电池",
        "12",
    )
    print("Packaged service: Chinese quantity and open shopping list", flush=True)
    img = Image.new("RGB", (850, 260), "white")
    draw = ImageDraw.Draw(img)
    font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 42)
    draw.text((15, 12), "已放入春风路东门丰巢柜", font=font, fill="black")
    draw.text((15, 85), "取件码 001-730", font=font, fill="black")
    draw.text((15, 160), "承运商：中国邮政", font=font, fill="black")
    buf = io.BytesIO()
    img.save(buf, format="WEBP", quality=92)
    staged = await run(
        "stage_image", {"data": base64.b64encode(buf.getvalue()).decode()}
    )
    assert "image_ref" in staged, staged
    r = await run(
        "capture",
        {
            "request_id": "windows-image",
            "intent": "pickup",
            "keep_evidence": True,
            "image_refs": [staged["image_ref"]],
        },
    )
    assert r["status"] == "processing", r
    for _ in range(8):
        r = await run("get_operation", {"request_id": "windows-image"})
        if r["status"] != "processing":
            break
        await asyncio.sleep(r["retry_after_seconds"])
    assert r["status"] == "completed" and r["items"][0]["code"] == "001-730", r
    parcel = r["items"][0]
    assert (
        parcel.get("carrier"),
        parcel.get("pickup_address"),
        parcel.get("pickup_type"),
    ) == ("中国邮政", "春风路东门丰巢柜", "快递柜"), parcel
    print("Standard MCP: WebP stage, reconnect, offline OCR, receipt", flush=True)
    return r["items"][0]["id"]


def desktop_probe(key):
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication
    from wuxu.desktop import Tray, launch

    errors = []
    opened = []
    worker = None

    def browse(url):
        opened.append(url.toString())
        if len(opened) == 1:
            QTimer.singleShot(0, verify)
        return True

    def verify():
        nonlocal worker
        app = QApplication.instance()
        tray = app.findChild(Tray)
        try:
            assert tray is not None
            worker = tray.worker
            tray.open_action.trigger()
            assert len(opened) == 2 and opened[0] == opened[1]
            origin, token = opened[0].split("/#")
            with urlopen(origin, timeout=10) as page:
                assert b'<script src="/app.js"' in page.read()
            for supplied in ("", "wrong-token", token):
                request = Request(
                    origin + "/api",
                    data=b'{"name":"list_pickups"}' if supplied == token else b"",
                    headers={"Origin": origin, "Authorization": "Bearer " + supplied},
                )
                try:
                    with urlopen(request, timeout=30) as response:
                        result = json.load(response)
                except HTTPError as error:
                    assert supplied != token and error.code == 403
                else:
                    assert supplied == token, "Unexpected unauthenticated response"
            assert [r["id"] for r in result["items"]] == [key], result
            assert result["items"][0]["code"] == "001-730"
            assert "\u6625\u98ce\u8def\u4e1c\u95e8\u4e30\u5de2\u67dc" in result["items"][0]["pickup_address"]
        except Exception as error:
            errors.append(error)
        finally:
            if tray is None:
                app.quit()
            else:
                tray.quit_action.trigger()

    def unexpected_warning(*args):
        raise AssertionError(args[-1])

    with (
        patch("wuxu.desktop.QDesktopServices.openUrl", side_effect=browse),
        patch("wuxu.desktop.QMessageBox.warning", side_effect=unexpected_warning),
    ):
        assert launch() == 0
    if errors:
        raise errors[0]
    assert worker is not None and not worker.is_alive()
    print("HTML workbench: launch entry, tray reopen and quit, protected API, shared pickup data", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--exe", type=Path)
    parser.add_argument("--cuteduck", type=Path)
    opts = parser.parse_args()
    exe = str(opts.exe.resolve()) if opts.exe else sys.executable
    args = [] if opts.exe else [str(PROJECT / "main.py")]
    with tempfile.TemporaryDirectory(prefix="wuxu-accept-") as folder:
        work = Path(folder)
        data = work / "data"
        env = {
            **os.environ,
            "WUXU_TEST_DATA_DIR": str(data),
            "WUXU_CALLER": "acceptance",
            "PYTHONUTF8": "1",
        }
        os.environ.update(WUXU_TEST_DATA_DIR=str(data), WUXU_CALLER="acceptance")
        try:
            key = asyncio.run(transport_probe(exe, args, work, env, opts.cuteduck))
            cap = subprocess.run(
                [exe, *args, "status"],
                cwd=work,
                env={**env, "PYTHONIOENCODING": "utf-8"},
                capture_output=True,
                timeout=30,
            )
            assert cap.returncode == 0, cap.stderr
            from wuxu import VERSION

            assert json.loads(cap.stdout)["version"] == VERSION
            desktop_probe(key)
            if opts.exe:
                import pefile

                gui = opts.exe.with_name("Wuxu-Desktop.exe")
                with pefile.PE(str(gui)) as pe:
                    assert pe.OPTIONAL_HEADER.Subsystem == 2  # Windows GUI
                    assert {3, 14, 16} <= {entry.id for entry in pe.DIRECTORY_ENTRY_RESOURCE.entries}
                print("Packaged GUI executable: Windows GUI subsystem, icon and version metadata", flush=True)
            # Check an unavailable isolated store by placing a regular file at its parent.
            blocked = work / "unavailable"
            blocked.write_text("fixture")
            failed = subprocess.run(
                [exe, *args, "status"],
                cwd=work,
                env={**env, "WUXU_TEST_DATA_DIR": str(blocked / "Wuxu")},
                capture_output=True,
                timeout=30,
            )
            assert failed.returncode == 1 and b"storage_unavailable" in failed.stdout, (
                failed.returncode,
                failed.stdout,
            )
            print("Alternate cwd and unavailable data root: passed", flush=True)
        finally:
            cred = data / "service.key"
            if cred.exists():
                pid = json.loads(
                    win32crypt.CryptUnprotectData(
                        cred.read_bytes(), None, None, None, 0
                    )[1]
                )["pid"]
                try:
                    handle = win32api.OpenProcess(win32con.SYNCHRONIZE, False, pid)
                except OSError as error:
                    if error.winerror != 87:
                        raise
                    handle = None
                if handle:
                    try:
                        stopped = subprocess.run(
                            [exe, *args, "stop"],
                            cwd=work,
                            env=env,
                            capture_output=True,
                            timeout=25,
                        )
                        assert stopped.returncode == 0, stopped.stderr
                        assert (
                            win32event.WaitForSingleObject(handle, 15000)
                            == win32event.WAIT_OBJECT_0
                        )
                    finally:
                        handle.Close()


if __name__ == "__main__":
    main()
