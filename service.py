"""Hold the service's simultaneous-stream lock while playing and release it after."""
import json
import sys
import time
from pathlib import Path

import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

ADDON = xbmcaddon.Addon()
sys.path.insert(0, str(Path(ADDON.getAddonInfo('path')) / 'resources' / 'lib'))
import magenta  # noqa: E402

LOCK = 'magentagr.lock'
NOW = 'magentagr.now'
START_SECONDS = 60


def main():
    monitor, player, window = xbmc.Monitor(), xbmc.Player(), xbmcgui.Window(10000)
    api, seen, begun, due, failures = None, None, 0, 0, 0
    playing = False

    def release(text):
        window.clearProperty(LOCK)
        window.clearProperty(NOW)
        try:
            api.lock(json.loads(text), 'unlock')
        except (magenta.Error, ValueError):
            pass
    while not monitor.waitForAbort(2):
        text = window.getProperty(LOCK)
        if not text:
            seen = None
            continue
        now = time.monotonic()
        if text != seen:
            api = api or magenta.Client(xbmcvfs.translatePath(ADDON.getAddonInfo('profile')))
            seen, begun, playing, failures = text, now, False, 0
            due = now + json.loads(text)['interval']
        if player.isPlayingVideo():
            playing = True
        elif playing or now - begun > START_SECONDS:
            release(text)
            seen = None
            continue
        if now < due:
            continue
        try:
            fresh = json.dumps(api.lock(json.loads(text), 'update'))
        except magenta.Error as error:
            failures += 1
            due = now + 10
            xbmc.log(f'[magentagr] {error}', xbmc.LOGWARNING)
            if failures >= 3:
                window.clearProperty(LOCK)
                player.stop()
                xbmcgui.Dialog().notification('MagentaTV GR', str(error), xbmcgui.NOTIFICATION_ERROR, 7000)
            continue
        # A channel change may have replaced the lock during the request.
        if window.getProperty(LOCK) == text:
            window.setProperty(LOCK, fresh)
            seen, failures, due = fresh, 0, now + json.loads(fresh)['interval']
    text = window.getProperty(LOCK)
    if text and api:
        release(text)


if __name__ == '__main__':
    main()
