"""MagentaTV GR for Kodi: QR sign-in, menus and playback."""
import json
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import parse_qsl, quote, urlencode

import xbmc
import xbmcaddon
import xbmcgui
import xbmcplugin
import xbmcvfs

ADDON = xbmcaddon.Addon()
sys.path.insert(0, str(Path(ADDON.getAddonInfo('path')) / 'resources' / 'lib'))
import magenta  # noqa: E402

NAME = 'MagentaTV GR'
ROOT = 'plugin://plugin.video.magentagr/'
LOCK = 'magentagr.lock'
NOW = 'magentagr.now'
DAYS = ('Δευτέρα', 'Τρίτη', 'Τετάρτη', 'Πέμπτη', 'Παρασκευή', 'Σάββατο', 'Κυριακή')
SIGN_IN = 'Σύνδεση με QR (εφαρμογή Telekom)'
SETTINGS = 'Ρυθμίσεις'
PROFILE = Path(xbmcvfs.translatePath(ADDON.getAddonInfo('profile')))


def log(text):
    xbmc.log('[magentagr] ' + text, xbmc.LOGWARNING)


def client(interactive=False):
    return magenta.Client(PROFILE, log, *((choose, ask_pin) if interactive else ()))


def choose(title, names):
    return xbmcgui.Dialog().select(title, names)


def ask_pin(retry):
    heading = 'Λάθος PIN. Δοκίμασε ξανά' if retry else 'PIN προφίλ MagentaTV'
    return xbmcgui.Dialog().numeric(0, heading, '', True)


class QRWindow(xbmcgui.WindowDialog):
    def __init__(self):
        super().__init__()
        self.closed = False
        width, height = self.getWidth(), self.getHeight()
        side = int(height * .5)
        left, top = (width - side) // 2, int(height * .24)
        self.shade = xbmcgui.ControlImage(0, 0, width, height, str(PROFILE / 'black.png'))
        self.image = xbmcgui.ControlImage(left, top, side, side, '')
        self.title = xbmcgui.ControlLabel(0, int(height * .06), width, 60, '', 'font13', '0xFFFFFFFF', alignment=2)
        self.help = xbmcgui.ControlLabel(0, int(height * .13), width, 60, '', 'font13', '0xFFFFFFFF', alignment=2)
        self.left = xbmcgui.ControlLabel(0, top + side + 30, width, 60, '', 'font13', '0xFFFFFFFF', alignment=2)
        self.addControls([self.shade, self.image, self.title, self.help, self.left])
        self.title.setLabel('Άνοιξε την εφαρμογή Telekom στο κινητό')
        self.help.setLabel('Εικόνα προφίλ  ›  Είσοδος με κωδικό QR  ›  σκάναρε')

    def onAction(self, action):
        if action.getId() in (xbmcgui.ACTION_NAV_BACK, xbmcgui.ACTION_PREVIOUS_MENU, xbmcgui.ACTION_STOP):
            self.closed = True


def draw(text):
    import pyqrcode
    from qrpng import png
    PROFILE.mkdir(mode=0o700, parents=True, exist_ok=True)
    (PROFILE / 'black.png').write_bytes(png([[1]], 8, 0))
    for old in PROFILE.glob('qr-*.png'):
        old.unlink()
    # A fresh name each time, because Kodi caches textures by path.
    path = PROFILE / f'qr-{int(time.time() * 1000)}.png'
    path.write_bytes(png(pyqrcode.create(text, error='Q').code))
    return path


def opened(api):
    count = len(api.media(refresh=True)['channels'])
    xbmcgui.Dialog().notification(NAME, f'Συνδέθηκες. {count} κανάλια διαθέσιμα.')
    inside = xbmc.getCondVisibility('Window.IsActive(videos)')
    xbmc.executebuiltin(f'Container.Update({ROOT},replace)' if inside else f'ActivateWindow(Videos,{ROOT},return)')


def login():
    api, monitor, window, path = client(True), xbmc.Monitor(), None, None
    # A saved session only needs its profile opened, not a new QR.
    try:
        return opened(api)
    except magenta.SignedOut:
        pass
    except magenta.Error as error:
        return xbmcgui.Dialog().ok(NAME, str(error))
    # The idle screensaver would cover the code while the phone is being set up.
    xbmc.executebuiltin('InhibitScreensaver(true)')
    try:
        session, renewals = api.qr_begin(), 0
        path = draw(session['text'])
        window = QRWindow()
        window.show()
        window.image.setImage(str(path), False)
        while not window.closed and not monitor.waitForAbort(2):
            remaining = int(session['expires'] - time.time())
            if remaining <= 0:
                renewals += 1
                if renewals > 4:
                    raise magenta.Error('Έληξε ο χρόνος σύνδεσης. Δοκίμασε ξανά.')
                session = api.qr_begin()
                path = draw(session['text'])
                window.image.setImage(str(path), False)
                continue
            window.left.setLabel(f'Ο κωδικός ανανεώνεται σε {remaining}″  ·  Πίσω για ακύρωση')
            if api.qr_poll(session):
                window.close()
                window = None
                path.unlink(missing_ok=True)
                return opened(api)
    except magenta.Error as error:
        if window:
            window.close()
            window = None
        xbmcgui.Dialog().ok(NAME, str(error))
    finally:
        xbmc.executebuiltin('InhibitScreensaver(false)')
        if window:
            window.close()
        if path:
            path.unlink(missing_ok=True)


def add(handle, label, query, folder=False, playable=False, art=None, plot='', genre=None, menu=None):
    item = xbmcgui.ListItem(label=label, offscreen=True)
    if menu:
        item.addContextMenuItems(menu)
    if playable:
        item.setProperty('IsPlayable', 'true')
    if art:
        item.setArt({'icon': art, 'thumb': art})
    if plot or playable:
        info = item.getVideoInfoTag()
        info.setTitle(label)
        info.setPlot(plot)
        if genre:
            info.setGenres([genre])
    xbmcplugin.addDirectoryItem(handle, ROOT + '?' + urlencode(query), item, folder)


def home(handle):
    try:
        client().media()
    except (magenta.SignedOut, magenta.NeedsPin) as error:
        add(handle, SIGN_IN if isinstance(error, magenta.SignedOut) else 'Άνοιγμα προφίλ με PIN', {'action': 'login'})
        add(handle, SETTINGS, {'action': 'settings'})
        return xbmcplugin.endOfDirectory(handle, cacheToDisc=False)
    except magenta.Error as error:
        # The menu stays usable, for example to sign out or try again.
        log(str(error))
        xbmcgui.Dialog().notification(NAME, str(error), xbmcgui.NOTIFICATION_ERROR, 7000)
    add(handle, 'Κανάλια', {'action': 'live'}, folder=True)
    add(handle, 'Replay TV · 7 ημέρες πίσω', {'action': 'replay'}, folder=True)
    for page, name in magenta.VOD_PAGES.items():
        add(handle, name, {'action': 'vod', 'page': page}, folder=True)
    add(handle, 'Αναζήτηση σε ταινίες και σειρές', {'action': 'search'})
    add(handle, SETTINGS, {'action': 'settings'})
    add(handle, 'Αποσύνδεση', {'action': 'logout'})
    xbmcplugin.endOfDirectory(handle, cacheToDisc=False)


def search():
    text = xbmcgui.Dialog().input('Αναζήτηση σε ταινίες και σειρές').strip()
    if text:
        xbmc.executebuiltin(f"Container.Update({ROOT}?{urlencode({'action': 'vod', 'q': text})})")


def listing(handle, only_channels):
    """Live channels. With only_channels the details are JSON, for remote control apps."""
    try:
        rows = client().channels()
    except magenta.Error as error:
        if not only_channels:
            log(str(error))
            xbmcgui.Dialog().notification(NAME, str(error), xbmcgui.NOTIFICATION_ERROR, 7000)
        return xbmcplugin.endOfDirectory(handle, succeeded=False)
    for row in rows:
        plot = '\n'.join(time.strftime('%H:%M', time.localtime(show['start'])) + '  ' + show['title']
                         for show in row['shows'])
        if only_channels:
            plot = json.dumps({k: row.get(k) for k in ('number', 'genre', 'logo', 'replay', 'shows')}, ensure_ascii=False)
        menu = [('Πρόγραμμα και replay', f"Container.Update({ROOT}?action=days&channel={row['id']})")] if row['replay'] else None
        add(handle, row['title'], {'action': 'play', 'channel': row['id']}, playable=True, art=row['logo'], plot=plot,
            genre=row['genre'], menu=menu)
    xbmcplugin.setContent(handle, 'videos')
    xbmcplugin.endOfDirectory(handle, cacheToDisc=False)


def replay(handle):
    try:
        for row in client().channels():
            if row['replay']:
                add(handle, row['title'], {'action': 'days', 'channel': row['id']}, folder=True, art=row['logo'])
    except magenta.Error as error:
        xbmcgui.Dialog().notification(NAME, str(error), xbmcgui.NOTIFICATION_ERROR, 7000)
    xbmcplugin.endOfDirectory(handle, cacheToDisc=False)


def days(handle, guid):
    today = time.localtime()
    for back in range(7):
        date = time.localtime(time.mktime((today.tm_year, today.tm_mon, today.tm_mday - back, 12, 0, 0, 0, 0, -1)))
        name = ('Σήμερα', 'Χθες')[back] if back < 2 else DAYS[date.tm_wday]
        add(handle, f'{name} {date.tm_mday}/{date.tm_mon}', {'action': 'programmes', 'channel': guid, 'day': -back}, folder=True)
    xbmcplugin.endOfDirectory(handle)


def programmes(handle, guid, day, machine):
    try:
        rows = client().programmes(guid, day)
    except magenta.Error as error:
        log(str(error))
        if not machine:
            xbmcgui.Dialog().notification(NAME, str(error), xbmcgui.NOTIFICATION_ERROR, 7000)
        return xbmcplugin.endOfDirectory(handle, succeeded=False)
    for row in rows:
        query = {'action': 'play', 'channel': guid, 'programme': row['id'], 'start': row['start']}
        if machine:
            add(handle, row['title'] or '?', query, playable=True, plot=json.dumps(row, ensure_ascii=False))
        elif row['replay']:
            clock = time.strftime('%H:%M', time.localtime(row['start']))
            label = f"{clock}  {row['title']}" + ('' if row['end'] <= time.time() else '  (από την αρχή)')
            add(handle, label, query, playable=True, plot=row['plot'])
    xbmcplugin.setContent(handle, 'videos')
    xbmcplugin.endOfDirectory(handle, cacheToDisc=False)


def vod(handle, query):
    """Films and series. Remote control apps ask for the same lists with format=json."""
    api, machine, page, row = client(), query.get('format') == 'json', query.get('page'), query.get('row')
    try:
        part = int(query.get('part') or 0)
        if query.get('title'):
            film = api.vod_title(query['title'])
            episodes = film.pop('episodes')
            if machine:
                add(handle, film['title'] or '?', {'action': 'playvod', 'id': film['id']}, playable=True,
                    plot=json.dumps(film, ensure_ascii=False))
            for x in episodes:
                if machine or not query.get('season') or str(x['season']) == query['season']:
                    label = f"{x['season']}×{x['number']:02d}  {x['title']}"
                    if machine or query.get('season') or len({e['season'] for e in episodes}) == 1:
                        add(handle, label, {'action': 'playvod', 'id': x['id']}, playable=True, art=film['poster'],
                            plot=json.dumps(x, ensure_ascii=False) if machine else x['plot'])
            if not machine and not query.get('season') and len({e['season'] for e in episodes}) > 1:
                for season in sorted({e['season'] for e in episodes}, reverse=True):
                    add(handle, f'Κύκλος {season}', {'action': 'vod', 'title': film['id'], 'season': season}, folder=True,
                        art=film['poster'])
        elif query.get('q') or row:
            rows = api.vod_search(query['q']) if query.get('q') else api.vod_items(page, row, part)
            for x in rows:
                plot = json.dumps(x, ensure_ascii=False) if machine else x['plot']
                target = {'action': 'vod', 'title': x['id']} if x['series'] else {'action': 'playvod', 'id': x['id']}
                add(handle, x['title'] or '?', target, folder=x['series'], playable=not x['series'], art=x['poster'], plot=plot)
            if not machine and query.get('q') and not rows:
                xbmcgui.Dialog().notification(NAME, 'Δεν βρέθηκε τίτλος μέσα στη συνδρομή.')
            if not machine and rows and rows[-1].get('more'):
                add(handle, 'Περισσότερα…', {'action': 'vod', 'page': page, 'row': row, 'part': part + 1}, folder=True)
        else:
            for x in api.vod_rows(page):
                add(handle, x['title'], {'action': 'vod', 'page': page, 'row': x['id']}, folder=True)
    except magenta.Error as error:
        log(str(error))
        if not machine:
            xbmcgui.Dialog().notification(NAME, str(error), xbmcgui.NOTIFICATION_ERROR, 7000)
        return xbmcplugin.endOfDirectory(handle, succeeded=False)
    xbmcplugin.setContent(handle, 'videos')
    xbmcplugin.endOfDirectory(handle, cacheToDisc=not machine)


def picture_height():
    try:
        throttled = subprocess.run(['vcgencmd', 'get_throttled'], capture_output=True, text=True, timeout=3).stdout.strip()
    except (FileNotFoundError, PermissionError, NotImplementedError):
        throttled = None  # not a Raspberry Pi. Android refuses and Windows does not find the command
    except (OSError, subprocess.SubprocessError):
        throttled = ''
    return magenta.best_height(throttled, ADDON.getSetting('quality'))


def widevine_ready():
    """Offer to install Widevine where it is missing. An installed module is left as it is, and Android has its own."""
    if xbmc.getCondVisibility('System.Platform.Android'):
        return True
    if any(Path(xbmcvfs.translatePath('special://home/cdm')).glob('*widevinecdm*')):
        return True
    import inputstreamhelper
    return bool(inputstreamhelper.Helper('mpd', drm='com.widevine.alpha').check_inputstream())


def prefer_greek(url, current):
    """Once this stream runs: Greek subtitles for foreign sound, or Greek sound where there are none."""
    subtitles, sound = (ADDON.getSetting(x) != 'false' for x in ('subtitles', 'greek_sound'))
    if not (subtitles or sound):
        return
    monitor, player = xbmc.Monitor(), xbmc.Player()
    for _ in range(60):
        if monitor.waitForAbort(1) or not current():
            return
        try:
            if player.isPlayingVideo() and player.getPlayingFile().split('|')[0] == url and player.getTime() > 0:
                break
        except RuntimeError:
            continue
    else:
        return

    def rpc(method, **params):
        return json.loads(xbmc.executeJSONRPC(json.dumps(
            dict(jsonrpc='2.0', id=1, method=method, params=params)))).get('result') or {}
    # Kodi's JSON-RPC names the language of the running audio track. xbmc.Player only lists them.
    # The player is number 1, or 0 after a title that failed to open.
    number = next((x['playerid'] for x in rpc('Player.GetActivePlayers') if x['type'] == 'video'), 1)
    answer = rpc('Player.GetProperties', playerid=number, properties=['currentaudiostream', 'subtitles', 'audiostreams'])
    audio = (answer.get('currentaudiostream') or {}).get('language') or ''
    text = magenta.greek_track(audio, answer.get('subtitles') or []) if subtitles else None
    voice = magenta.greek_track(audio, answer.get('audiostreams') or []) if sound else None
    if not current():
        return
    if text is not None:
        player.setSubtitleStream(text)
        player.showSubtitles(True)
    elif voice is not None:
        player.setAudioStream(voice)
    if subtitles and (text is None and voice is not None or audio.lower() in magenta.GREEK):
        player.showSubtitles(False)


def play(handle, guid, programme=None, start=0, film=None):
    if not widevine_ready():
        return xbmcplugin.setResolvedUrl(handle, False, xbmcgui.ListItem())
    window = xbmcgui.Window(10000)
    api = client()

    def give_back():
        # Without this, zapping counts as two devices.
        previous = window.getProperty(LOCK)
        window.clearProperty(LOCK)
        if previous:
            try:
                api.lock(json.loads(previous), 'unlock')
            except (magenta.Error, ValueError):
                pass
    api.before_stream = give_back
    try:
        stream = (api.play_vod(film) if film else api.play_programme(guid, programme, start) if programme
                  else api.play(guid))
    except magenta.Error as error:
        log(str(error))
        xbmcgui.Dialog().notification(NAME, str(error), xbmcgui.NOTIFICATION_ERROR, 7000)
        return xbmcplugin.setResolvedUrl(handle, False, xbmcgui.ListItem())
    # Remote control apps read this to show what is on. It holds no address or token.
    window.setProperty(NOW, json.dumps({k: stream.get(k) for k in ('title', 'kind', 'show', 'start', 'programme', 'vod')} | {'channel': guid}))
    if stream['lock']:
        window.setProperty(LOCK, json.dumps(stream['lock']))
    headers = urlencode({'User-Agent': magenta.UA, 'Origin': magenta.SITE, 'Referer': magenta.SITE + '/'}, quote_via=quote)
    label = ' · '.join(filter(None, (stream['title'], stream.get('show')))) or NAME
    item = xbmcgui.ListItem(label=label, path=stream['url'], offscreen=True)
    item.getVideoInfoTag().setTitle(label)
    item.setContentLookup(False)
    item.setMimeType('application/dash+xml')
    item.setProperty('inputstream', 'inputstream.adaptive')
    item.setProperty('inputstream.adaptive.manifest_headers', headers)
    item.setProperty('inputstream.adaptive.stream_headers', headers)
    height = picture_height()
    if height != 'auto':
        item.setProperty('inputstream.adaptive.stream_selection_type', 'fixed-res')
        item.setProperty('inputstream.adaptive.chooser_resolution_max', height)
        item.setProperty('inputstream.adaptive.chooser_resolution_secure_max', height)
    item.setProperty('inputstream.adaptive.license_type', 'com.widevine.alpha')
    item.setProperty('inputstream.adaptive.license_key',
                     stream['license'] + '|' + headers + '&Content-Type=application%2Foctet-stream|R{SSM}|')
    if stream['subtitles']:
        item.setSubtitles(api.save_subtitles(stream['subtitles']))
    mark = window.getProperty(NOW)
    xbmcplugin.setResolvedUrl(handle, True, item)
    prefer_greek(stream['url'], lambda: window.getProperty(NOW) == mark)


def run(handle, query):
    action = query.get('action')
    if action == 'play' and query.get('channel'):
        play(handle, query['channel'], query.get('programme'), int(query.get('start') or 0))
    elif action == 'playvod' and query.get('id'):
        play(handle, None, film=query['id'])
    elif action == 'vod':
        vod(handle, query)
    elif action == 'replay':
        replay(handle)
    elif action == 'days':
        days(handle, query['channel'])
    elif action == 'programmes':
        programmes(handle, query['channel'], int(query.get('day') or 0), query.get('format') == 'json')
    elif action == 'login':
        if handle >= 0:
            # Opened as a page by a remote control app. Leave a retry item behind the QR window.
            add(handle, 'Σύνδεση ή PIN', {'action': 'login'})
            xbmcplugin.endOfDirectory(handle, cacheToDisc=False)
        login()
    elif action == 'logout':
        if xbmcgui.Dialog().yesno(NAME, 'Αποσύνδεση από το MagentaTV;'):
            client().sign_out()
            xbmc.executebuiltin('Container.Refresh')
    elif action == 'search':
        search()
    elif action == 'settings':
        ADDON.openSettings()
    elif action in ('live', 'channels'):
        listing(handle, action == 'channels')
    else:
        home(handle)


if __name__ == '__main__':
    run(int(sys.argv[1]), dict(parse_qsl(sys.argv[2].lstrip('?'))))
