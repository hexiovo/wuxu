import asyncio
import json
import multiprocessing
import sys


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "desktop"
    if mode == "serve":
        from wuxu.local import serve

        serve()
    elif mode == "mcp":
        from wuxu.mcp_server import run

        asyncio.run(run())
    elif mode == "status":
        from wuxu.local import call

        result = call("get_capabilities")
        print(json.dumps(result, ensure_ascii=not sys.stdout.isatty(), indent=2))
        return 0 if result["status"] == "ok" else 1
    elif mode == "stop":
        from wuxu.local import endpoint, post

        try:
            r = post(endpoint(), "shutdown", {}, "personal", True, 15)
        except (FileNotFoundError, ConnectionRefusedError):
            return 0
        return 0 if r["status"] == "ok" else 1
    elif mode == "desktop":
        from wuxu.desktop import launch

        return launch()
    else:
        print("Wuxu [desktop | mcp | status | serve]", file=sys.stderr)
        return 2


if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(main())
