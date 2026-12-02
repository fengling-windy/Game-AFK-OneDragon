import os
import sys

if os.environ.get("AFK_MONITOR") == "1":
    try:
        import afk_hook

        afk_hook.install()
    except Exception as exc:
        if os.environ.get("AFK_MONITOR_DEBUG") == "1":
            try:
                sys.stderr.write("[sitecustomize] afk_hook.install failed: {0}\n".format(exc))
            except OSError:
                pass
