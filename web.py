"""Tiny HTTP server. Render needs an open port, and UptimeRobot can ping /health to keep the free plan awake."""
import logging

from aiohttp import web

import config

log = logging.getLogger("web")


async def health(request):
    return web.Response(text="ok")


async def start():
    app = web.Application()
    app.router.add_get("/", health)
    app.router.add_get("/health", health)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", config.PORT).start()
    log.info("Health server on port %s", config.PORT)
    return runner
