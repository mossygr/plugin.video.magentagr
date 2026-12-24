"""Run from the add-on's folder with: python3 -m unittest discover tests"""
import json
import os
import struct
import sys
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, parse_qsl, urlsplit

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'resources' / 'lib'))
import magenta  # noqa: E402
import qrpng  # noqa: E402

PAGE = '''<form id="kc-form-login" action="https://auth.telekom.gr/login-actions/authenticate?a=1&amp;b=2" method="post">
<input type="hidden" name="formSubmitType" value="usernameSubmit"><input name="otp" value=""><input name="guid"></form>
<script>drawQRCode("a=KEY,b=5,c=1","KEY");</script>'''
SMIL = b'''<smil xmlns="http://www.w3.org/2005/SMIL21/Language"><head>
<meta name="concurrencyInstance" content="x"/><meta name="updateLockInterval" content="60"/>
<meta name="concurrencyServiceUrl" content="http://concurrency.delivery.eu.theplatform.com/concurrency"/>
<meta name="lockId" content="L"/><meta name="lockSequenceToken" content="S"/><meta name="lock" content="E"/></head>
<body><seq><switch><ref src="http://cdn.cosmotetvott.gr/live.mpd" type="application/dash+xml">
<param name="trackingData" value="aid=1|pid=PID9|d=2"/></ref></switch></seq></body></smil>'''


class Magenta(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name) / 'data'
        self.logs = []
        self.api = magenta.Client(self.folder, self.logs.append)

    def replies(self, table):
        self.sent = []

        def fetch(url, data=None, headers=None, timeout=15):
            self.sent.append((url, data, headers or {}))
            for part, reply in table.items():
                if part in url:
                    reply = reply.pop(0) if isinstance(reply, list) else reply
                    status, head, body = reply if isinstance(reply, tuple) else (200, {}, reply)
                    return status, head, body if isinstance(body, bytes) else json.dumps(body).encode()
            raise AssertionError(url)
        self.api.fetch = fetch

    def test_hosts(self):
        for good in ('https://link.theplatform.eu/s/x', 'https://auth.telekom.gr/a'):
            self.assertTrue(magenta.allowed(good))
        for bad in ('http://auth.telekom.gr/', 'https://eviltelekom.gr/', 'https://telekom.gr.evil.org/',
                    'https://u@telekom.gr/', 'file:///etc/passwd'):
            self.assertFalse(magenta.allowed(bad))
        with self.assertRaises(magenta.Error):
            self.api.fetch('https://example.org/')

    def test_qr_login(self):
        self.replies({'openid-connect/auth': PAGE.encode(),
                      'doPolling': [b'', {'guid': 'G', 'otp': 'O'}],
                      'login-actions': (302, {'Location': magenta.REDIRECT + '?code=CODE1'}, b''),
                      'content/root': {'start': {'href': 'https://mwapi-prod.magentatv.gr/start'}},
                      'keycloak/exchange': {'guid': 'G'}})
        session = self.api.qr_begin()
        self.assertEqual((session['text'], session['key']), ('a=KEY,b=5,c=1', 'KEY'))
        self.assertEqual(session['action'], 'https://auth.telekom.gr/login-actions/authenticate?a=1&b=2')
        self.assertFalse(self.api.qr_poll(session))
        self.assertTrue(self.api.qr_poll(session))
        form = next(parse_qs(d.decode()) for u, d, _ in self.sent if 'login-actions' in u)
        self.assertEqual((form['formSubmitType'], form['otp'], form['guid']), (['qrCodeScanned'], ['O'], ['G']))
        self.assertEqual(json.loads(self.sent[-1][1]), {'code': 'CODE1', 'redirectUri': magenta.REDIRECT})
        for name in ('cookies.txt', 'state.json'):
            self.assertEqual(os.stat(self.folder / name).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(self.folder).st_mode & 0o777, 0o700)

    def test_menu_steps(self):
        base = 'https://mwapi-prod.magentatv.gr/'
        self.replies({'content/root': {'start': {'href': base + 'start'}},
                      base + 'start': {'availableSubscribers': [{'title': 'Σπίτι', 'select': {'href': base + 'sub'}}]},
                      base + 'sub': {'availableProfiles': [{'title': 'Α', 'select': {'href': base + 'pa'}},
                                                           {'title': 'Β', 'select': {'href': base + 'pb'}}]},
                      base + 'pb': {'getChannelsMedia': {'href': base + 'media'}}})
        with self.assertRaises(magenta.NeedsPin):
            self.api.menu()
        self.api.choose = pick = Mock(return_value=1)
        self.assertIn('getChannelsMedia', self.api.menu())
        self.api.menu()
        pick.assert_called_once_with('Προφίλ', ['Α', 'Β'])

    def test_profile_pin(self):
        base = 'https://mwapi-prod.magentatv.gr/'
        profile = {'name': 'Εγώ', 'pinAction': 'true', 'switchProfile': {'href': base + 'switch', 'http:method': 'POST'},
                   'validatePin': {'href': base + 'check', 'http:method': 'POST'}}
        table = {'content/root': {'start': {'href': base + 'start'}}, base + 'start': {'availableProfiles': [profile]},
                 base + 'switch': {'getChannelsMedia': {'href': base + 'media'}},
                 base + 'check': [{'success': 'true', 'valid': 'false'}, {'success': 'true', 'valid': 'true'}],
                 base + 'media': {'token': 'T', 'entries': [{'channel': {'guid': 'X1'},
                                                             'url': 'https://link.theplatform.eu/s/a/b'}]}}
        self.replies(table)
        with self.assertRaises(magenta.NeedsPin):
            self.api.media()
        self.assertFalse(any('switch' in url for url, _, _ in self.sent))
        self.api.ask_pin = Mock(side_effect=['1111', '2468'])
        self.assertEqual(list(self.api.media()['channels']), ['X1'])
        self.assertEqual([c.args for c in self.api.ask_pin.call_args_list], [(False,), (True,)])
        self.assertEqual(json.loads(next(d for u, d, _ in self.sent if u == base + 'switch')), {'pin': '2468'})
        self.assertNotIn('2468', (self.folder / 'state.json').read_text() + str(self.logs))
        self.api.media(refresh=True)
        self.assertEqual(self.api.ask_pin.call_count, 2)

    def test_open_profile(self):
        base = 'https://mwapi-prod.magentatv.gr/'
        self.replies({base + 'switch': {}})
        self.api.select([{'name': 'Παιδιά', 'pinAction': 'false', 'switchProfile': {'href': base + 'switch'}}], 'profile')
        self.assertEqual(json.loads(self.sent[0][1]), {'pin': ''})

    def test_signed_out_and_errors(self):
        base = 'https://mwapi-prod.magentatv.gr/'
        self.replies({'content/root': {'start': {'href': base + 'start'}}, base + 'start': {'guestLogin': {}}})
        with self.assertRaises(magenta.SignedOut):
            self.api.menu()
        self.replies({'x': {'code': 'NotAuthenticatedUser'}})
        with self.assertRaises(magenta.SignedOut):
            self.api.call(base + 'x')
        self.replies({'x': (409, {}, {'code': 'DeviceLimitReached', 'token': 'SECRET'})})
        with self.assertRaisesRegex(magenta.Error, 'όριο συσκευών'):
            self.api.call(base + 'x')
        self.assertNotIn('SECRET', str(self.logs))
        self.assertNotIn('SECRET', magenta.shape({'token': 'SECRET', 'rows': [{'a': 'SECRET'}]}))

    def test_channels_and_play(self):
        self.api.state['menu'] = {'getChannelsMedia': {'href': 'https://mwapi-prod.magentatv.gr/media'}}
        now = time.time()
        iso = lambda t: time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(t))
        row = dict(type='channel', guid='X1', title='ΕΡΤ1', isTestChannel=False, logos={},
                   items=[dict(title='Μετά', startTime=iso(now + 60), endTime=iso(now + 900)),
                          dict(title='Τώρα', startTime=iso(now - 60), endTime=iso(now + 60)),
                          dict(title='Παλιό', startTime=iso(now - 900), endTime=iso(now - 60))])
        self.replies({'/media': {'token': 'TOK', 'entries': [
                          {'channel': {'guid': 'X1'}, 'content': [{'url': 'http://link.theplatform.eu/s/acc/m1'}]}]},
                      'epg/tv/channels': {'channels': [{'guid': 'X1', 'callSign': 'one'}, {'guid': 'X2', 'callSign': 'two'}]},
                      'epg/listings': [(500, {}, {'code': 'InternalServerError'}), {'channels': [
                          dict(row, number=3, genre='Ελληνικά', catchupHours=168)]}],
                      'channels/schedule': {'stripes': {'channels': [row, dict(row, guid='X2')]}},
                      '/s/acc/m1': [(403, {}, b''), SMIL]})
        rows = self.api.channels()
        self.assertEqual([x['id'] for x in rows], ['X1'])
        self.assertEqual([x['title'] for x in rows[0]['shows']], ['Τώρα', 'Μετά'])
        self.assertFalse(rows[0]['replay'])
        rows = self.api.channels()
        self.assertEqual([(x['id'], x['genre'], x['replay'], x['number']) for x in rows], [('X1', 'Ελληνικά', True, 3)])
        self.assertIn('callSigns=one', self.sent[-1][0])
        self.assertNotIn('two', self.sent[-1][0])
        stream = self.api.play('X1')
        url, _, headers = self.sent[-1]
        self.assertEqual(headers['Authorization'], 'Basic OlRPSw==')
        self.assertEqual(parse_qs(urlsplit(url).query)['formats'], ['MPEG-DASH'])
        self.assertEqual(stream['url'], 'https://cdn.cosmotetvott.gr/live.mpd')
        query = parse_qs(urlsplit(stream['license']).query)
        self.assertEqual((query['releasePid'], query['token'], query['account']), (['PID9'], ['TOK'], [magenta.ACCOUNT]))
        self.assertEqual((stream['lock']['interval'], stream['lock']['url'][:8]), (60, 'https://'))
        with self.assertRaises(magenta.Error):
            self.api.play('X2')

    def replay_setup(self, **answer):
        base, now = 'https://mwapi-prod.magentatv.gr/', int(time.time())
        iso = lambda t: time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(t))
        self.api.state.update(names={'X1': 'ΕΡΤ1'}, signs=dict(expires=now + 999, map={'X1': 'one'}),
                              media=dict(channels={'X1': 'https://link.eu.theplatform.com/s/a/live'}, token='T', expires=now + 999))
        old = dict(guid='P1', title='Παλιό', startTime=iso(now - 7200), endTime=iso(now - 3600), availableForCatchup=True,
                   expirationDate=iso(now + 9999), play={'href': base + 'catalog/plays/el'})
        current = dict(old, guid='P2', title='Τώρα', startTime=iso(now - 600), endTime=iso(now + 600))
        later = dict(old, guid='P3', title='Μετά', startTime=iso(now + 600), endTime=iso(now + 900))
        off = dict(old, guid='P4', startTime=iso(now - 3600), endTime=iso(now - 600), availableForCatchup=False)
        self.replies({'epg/listings': {'channels': [{'guid': 'X1', 'items': [later, old, off, current]}]},
                      base + 'catalog/plays/el': dict({'token': 'REPLAYTOKEN', 'entries': [
                          {'type': 'STARTOVER', 'signedPublicUrl': 'https://link.eu.theplatform.com/s/a/start?format=SMIL'},
                          {'type': 'CATCHUP', 'signedPublicUrl': 'https://link.eu.theplatform.com/s/a/catch?format=SMIL'}]}, **answer),
                      '/s/a/': SMIL})
        return now

    def test_replay(self):
        now = self.replay_setup()
        stream = self.api.play_programme('X1', 'P1', now - 7200)
        self.assertEqual((stream['kind'], stream['show'], stream['title']), ('replay', 'Παλιό', 'ΕΡΤ1'))
        self.assertIn('/s/a/catch', self.sent[-1][0])
        self.assertIn('token=REPLAYTOKEN', stream['license'])
        self.assertEqual(self.api.play_programme('X1', 'P2', now - 600)['kind'], 'startover')
        self.assertIn('/s/a/start', self.sent[-1][0])
        for programme, start in (('P4', now - 3600), ('P1', now), ('P9', now - 7200)):
            with self.assertRaises(magenta.Error):
                self.api.play_programme('X1', programme, start)

    @patch('time.sleep')
    def test_service_failure(self, sleep):
        now = self.replay_setup()
        fetch, plays, given = self.api.fetch, [], []
        self.api.before_stream = lambda: given.append(len(plays))

        def failing(times):
            plays.clear()

            def reply(url, *args, **kw):
                if '/catalog/plays/' not in url:
                    return fetch(url, *args, **kw)
                plays.append(url)
                return (500, {}, b'{"code": "InternalServerError"}') if len(plays) <= times else fetch(url, *args, **kw)
            self.api.fetch = reply
        failing(1)
        self.assertEqual(self.api.play_programme('X1', 'P2', now - 600)['kind'], 'startover')
        self.assertEqual((len(plays), given), (2, [2]))  # the old stream is given back only after the good answer
        failing(9)
        with self.assertRaisesRegex(magenta.Error, 'Πρόσκαιρο'):
            self.api.play_programme('X1', 'P2', now - 600)
        self.assertEqual((len(plays), given), (3, [2]))

    def test_parental_limit(self):
        now = self.replay_setup(programExceedsParentalRating=True)
        with self.assertRaisesRegex(magenta.Error, 'γονικού'):
            self.api.play_programme('X1', 'P1', now - 7200)
        self.assertFalse(any('theplatform' in url for url, _, _ in self.sent))

    def test_programmes(self):
        now = self.replay_setup()
        rows = {x['id']: x for day in (-1, 0, 1) for x in self.api.programmes('X1', day)}
        self.assertEqual({k: v['replay'] for k, v in rows.items()}, {'P1': True, 'P2': True, 'P3': False, 'P4': False})
        for day in (-8, 2):
            with self.assertRaises(magenta.Error):
                self.api.programmes('X1', day)

    def vod_setup(self, answer=None, **extra):
        base, link = magenta.API, lambda path: {'href': magenta.API + path}
        self.api.state.update(media=dict(channels={'X1': 'x'}, token='T', expires=time.time() + 999))
        film = dict(guid='F1', type='movie', title='Ταινία', year=1999, duration=5400, rating='pg', play=link('plays/F1'),
                    posters={'medium': 'https://tr.static.cdns.cosmotetvott.gr/p.jpg'}, isTVOD=False, isEST=False)
        rent, buy = dict(film, guid='F2', isTVOD=True, price='4.99'), dict(film, guid='F3', isEST=True)
        live, soon = dict(film, guid='F4', channelGuid='X1'), dict(film, guid='F5', play=None)
        episode = lambda n: dict(film, guid=f'E{n}', type='episode', title=f'Επεισόδιο {n}', episodeNumber=n)
        series = dict(film, guid='S1', type='series', title='Σειρά', genres=['Δράμα'], seasons=[
            {'seasonNumber': 1, 'episodes': [episode(1)]}, {'seasonNumber': 2, 'episodes': [episode(2), dict(episode(3), isTVOD=True)]}])
        rows = [{'title': 'Δες', 'appendRightOfTitle': 'Δράσης', 'type': 'REGULAR', 'getItemsUrl': link('few'),
                 'explore': {'more': link('list?mpxMin=1&mpxMax=5&tags=a')}},
                {'title': 'Ταινίες για Εσένα', 'appendRightOfTitle': 'Όνομα', 'type': 'REGULAR', 'getItemsUrl': link('reco')},
                {'title': 'TOP 20', 'type': 'RECOMMENDATIONS', 'getItemsUrl': link('top')}]
        self.replies({'reco/pages/FILMS': {'ribbons': rows}, 'v3.4/list': {'items': [film, rent, buy, live, soon]},
                      'v3.4/reco': {'items': [film, series]}, 'catalog/search': {'items': [rent, film]},
                      'guid=F1': film, 'guid=F2': rent, 'guid=S1': series, 'guid=E1': episode(1),
                      base + 'plays': answer or {'token': 'VODTOKEN', 'entries': [
                          {'type': 'TRAILER', 'signedPublicUrl': 'https://link.eu.theplatform.com/s/a/trailer'},
                          {'type': 'VOD', 'signedPublicUrl': 'http://link.eu.theplatform.com/s/a/film?format=SMIL'}]},
                      '/s/a/': SMIL})

    def test_vod_lists(self):
        self.vod_setup()
        rows = self.api.vod_rows('FILMS')
        self.assertEqual([x['title'] for x in rows], ['Δράσης', 'Ταινίες για Εσένα', 'TOP 20'])  # no profile name
        items = self.api.vod_items('FILMS', rows[0]['id'], 1)
        self.assertIn('mpxMin=6&mpxMax=10', self.sent[-1][0])
        self.assertEqual([(x['id'], x['minutes'], x['more']) for x in items], [('F1', 90, True)])  # paid and live left out
        self.assertEqual(self.api.vod_items('FILMS', rows[1]['id'], 1), [])
        self.assertEqual([x['id'] for x in self.api.vod_search('ταινία')], ['F1'])
        for page, row in (('MOVIES_CLUB', 'x'), ('FILMS', 'nope')):
            with self.assertRaises(magenta.Error):
                self.api.vod_items(page, row)

    def test_vod_series(self):
        self.vod_setup()
        title = self.api.vod_title('S1')
        self.assertEqual([(x['id'], x['season'], x['number']) for x in title['episodes']], [('E1', 1, 1), ('E2', 2, 2)])
        with self.assertRaises(magenta.Error):
            self.api.vod_title('F2')

    def test_vod_play(self):
        self.vod_setup()
        for guid in ('F1', 'E1'):
            stream = self.api.play_vod(guid)
            self.assertEqual((stream['kind'], stream['vod']), ('vod', guid))
            self.assertIn('token=VODTOKEN', stream['license'])
            self.assertTrue(self.sent[-1][0].startswith('https://link.eu.theplatform.com/s/a/film'))

    def test_vod_never_opens_paid_or_restricted(self):
        self.vod_setup()
        with self.assertRaises(magenta.Error):
            self.api.play_vod('F2')
        self.assertFalse(any('plays' in url for url, _, _ in self.sent))
        for answer in ({'token': 'T', 'programExceedsParentalRating': True, 'entries': [{'type': 'VOD', 'signedPublicUrl': 'https://link.eu.theplatform.com/s/a/x'}]},
                       {'token': 'T', 'entries': [{'type': 'TRAILER', 'signedPublicUrl': 'https://link.eu.theplatform.com/s/a/x'}]}):
            self.vod_setup(answer)
            with self.assertRaises(magenta.Error):
                self.api.play_vod('F1')
            self.assertFalse(any('/s/a/' in url for url, _, _ in self.sent))

    def test_subtitles(self):
        text = '<textstream src="http://tr.vod.cdns.cosmotetvott.gr/{}" type="{}" lang="{}" {}/>'
        tracks = ''.join((text.format('a.vtt', 'text/vtt', 'el', ''), text.format('a.srt', 'text/srt', 'el', ''),
                          text.format('cc.vtt', 'text/vtt', 'el', 'closedCaptions="true"'), text.format('b.srt', 'text/srt', 'en-US', ''),
                          text.format('c.xml', 'application/ttaf+xml', 'en', ''),
                          '<textstream src="https://example.org/x.vtt" type="text/vtt" lang="fr"/>'))
        found = magenta.parse_smil(SMIL.replace(b'<switch>', tracks.encode() + b'<switch>'))
        self.assertTrue(found['url'].endswith('live.mpd'))
        self.assertEqual([(x['language'], x['ending'], x['hearing']) for x in found['subtitles']],
                         [('el', 'vtt', False), ('el', 'vtt', True), ('en-us', 'srt', False)])
        self.assertEqual(magenta.parse_smil(SMIL)['subtitles'], [])
        self.replies({'cc.vtt': (404, {}, b''), 'a.vtt': (200, {}, b'WEBVTT'), 'b.srt': (200, {}, b'1')})
        paths = self.api.save_subtitles(found['subtitles'])
        self.assertEqual([Path(x).name for x in paths], ['MagentaTV.el.vtt', 'MagentaTV.en.srt'])
        self.assertEqual(Path(paths[0]).read_bytes(), b'WEBVTT')
        self.api.save_subtitles([])
        self.assertFalse(Path(paths[0]).exists())

    def test_greek_track(self):
        for audio, tracks, index in (('eng', ['eng', 'gre'], 1), ('gre', ['gre'], None), ('eng', ['eng'], None), ('', ['gre'], None)):
            self.assertEqual(magenta.greek_track(audio, [dict(index=i, language=x) for i, x in enumerate(tracks)]), index)

    def test_best_height(self):
        for throttled, wanted, height in (('throttled=0x0', '', '1080p'), ('throttled=0x50005', '', '720p'), ('throttled=0x50000', '', '720p'), ('', '', '720p'), (None, '', '1080p'), (None, 'device', '1080p'),
                                          ('throttled=0x50005', '1080p', '1080p'), ('throttled=0x0', 'auto', 'auto'), ('throttled=0x0', 'x', '1080p')):
            self.assertEqual(magenta.best_height(throttled, wanted), height)

    def test_lock(self):
        lock = magenta.parse_smil(SMIL)['lock']
        self.replies({'/update': [{'updateResponse': {'id': 'L2', 'sequenceToken': 'S2', 'encryptedLock': 'E2'}},
                                  {'isException': True}], '/unlock': {'unlockResponse': {}}})
        fresh = self.api.lock(lock, 'update')
        self.assertEqual((fresh['id'], fresh['sequence'], fresh['lock']), ('L2', 'S2', 'E2'))
        with self.assertRaises(magenta.Error):
            self.api.lock(fresh, 'update')
        self.assertIsNone(self.api.lock(fresh, 'unlock'))
        self.assertIn('_clientId=webtvPlayer', self.sent[-1][0])

    def test_refused_stream(self):
        smil = (b'<smil><body><seq><ref src="x" title="t" abstract="a"><param name="isException" value="true"/>'
                b'<param name="exception" value="ConcurrencyLimitViolation"/></ref></seq></body></smil>')
        with self.assertRaisesRegex(magenta.Error, 'συσκευές'):
            magenta.parse_smil(smil)
        with self.assertRaises(magenta.Error):
            magenta.parse_smil(b'<html>')

    def test_png(self):
        data = qrpng.png([[1, 0], [0, 1]], 3, 1)
        self.assertEqual(struct.unpack('!II', data[16:24]), (12, 12))
        size = struct.unpack('!I', data[33:37])[0]
        pixels = zlib.decompress(data[41:41 + size])
        self.assertEqual((len(pixels), pixels[3 * 13 + 1 + 3], pixels[1]), (12 * 13, 0, 255))


class Service(unittest.TestCase):
    def run_service(self, steps):
        """Drive the background loop with a fake Kodi, one step per two seconds."""
        clock, props, calls = [0], {}, []
        window = Mock(getProperty=lambda k: props.get(k, ''), setProperty=props.__setitem__,
                      clearProperty=lambda k: props.pop(k, None))
        player = Mock()
        pending = list(steps)

        def wait(seconds):
            clock[0] += seconds
            if not pending:
                return True
            pending.pop(0)(props, player)
            return False

        def lock(value, action):
            calls.append((action, value['id'], clock[0]))
            if value['id'] == 'bad':
                raise magenta.Error('limit')
            return dict(value, id=value['id'] + '+')
        kodi = dict(xbmc=Mock(Monitor=lambda: Mock(waitForAbort=wait), Player=lambda: player),
                    xbmcgui=Mock(Window=lambda n: window), xbmcaddon=Mock(), xbmcvfs=Mock())
        kodi['xbmcaddon'].Addon().getAddonInfo.return_value = '/nonexistent'
        source = ROOT / 'service.py'
        space = {'__name__': 'service'}
        with patch.dict(sys.modules, kodi), patch.object(magenta, 'Client', return_value=Mock(lock=lock)), \
                patch('time.monotonic', lambda: clock[0]):
            exec(compile(source.read_text(), str(source), 'exec'), space)
            space['main']()
        return calls, props, player

    @staticmethod
    def begin(name):
        def step(props, player):
            props['magentagr.lock'] = json.dumps({'id': name, 'interval': 10})
            player.isPlayingVideo.return_value = True
        return step

    def test_renews_then_releases(self):
        stop = lambda props, player: setattr(player.isPlayingVideo, 'return_value', False)
        idle = lambda props, player: None
        calls, props, _ = self.run_service([self.begin('A')] + [idle] * 11 + [stop, idle])
        self.assertEqual([c[:2] for c in calls], [('update', 'A'), ('update', 'A+'), ('unlock', 'A++')])
        self.assertEqual(calls[1][2] - calls[0][2], 10)
        self.assertEqual(props, {})

    def test_refused_lock_stops_playback(self):
        calls, props, player = self.run_service([self.begin('bad')] + [lambda *a: None] * 20)
        self.assertEqual(len(calls), 3)
        player.stop.assert_called_once()
        self.assertEqual(props, {})

    def test_never_started(self):
        def failed(props, player):
            self.begin('A')(props, player)
            player.isPlayingVideo.return_value = False
        calls, props, _ = self.run_service([failed] + [lambda *a: None] * 40)
        self.assertEqual(calls[-1][0], 'unlock')
        self.assertEqual(props, {})


class Menu(unittest.TestCase):
    """The pages of main.py with a fake Kodi and a fake client."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        (self.home / 'cdm').mkdir()
        self.settings, self.props = {}, {}
        self.android, self.no_command = False, FileNotFoundError
        self.api = Mock()
        self.api.play.return_value = dict(title='ΕΡΤ1', kind='live', url='https://x/a.mpd', lock={'id': 'L'}, license='L?',
                                          subtitles=[])

    def open(self, query):
        gui, plugin, helper = Mock(), Mock(), Mock()
        gui.Dialog().input.return_value = ' Lucky & Co '
        gui.ListItem.side_effect = lambda **kw: Mock(label=kw.get('label'))
        gui.Window.return_value = Mock(getProperty=lambda k: self.props.get(k, ''), setProperty=self.props.__setitem__,
                                       clearProperty=lambda k: self.props.pop(k, None))
        helper.Helper().check_inputstream.return_value = False
        addon = Mock(getAddonInfo=lambda k: str(ROOT if k == 'path' else self.home),
                     getSetting=lambda k: self.settings.get(k, ''))
        self.kodi = Mock(getCondVisibility=lambda text: self.android and text == 'System.Platform.Android')
        fake = dict(xbmc=self.kodi, xbmcgui=gui, xbmcplugin=plugin, xbmcaddon=Mock(Addon=lambda: addon),
                    xbmcvfs=Mock(translatePath=lambda p: p.replace('special://home', str(self.home))),
                    inputstreamhelper=helper)
        space = {'__name__': 'main'}
        with patch.dict(sys.modules, fake), patch.object(magenta, 'Client', return_value=self.api), \
                patch('subprocess.run', side_effect=self.no_command):
            exec(compile((ROOT / 'main.py').read_text(encoding='utf-8'), 'main.py', 'exec'), space)
            self.prefer_greek, space['prefer_greek'] = space['prefer_greek'], Mock()
            space['run'](1, dict(parse_qsl(query)))
        self.gui, self.plugin, self.helper, self.addon = gui, plugin, helper, addon
        return [(c.args[2].label, dict(parse_qsl(urlsplit(c.args[1]).query)), c.args[3])
                for c in plugin.addDirectoryItem.call_args_list]

    def test_home(self):
        rows = self.open('')
        self.assertEqual([x[1]['action'] for x in rows],
                         ['live', 'replay'] + ['vod'] * 4 + ['search', 'settings', 'logout'])
        self.assertEqual([x[2] for x in rows], [True] * 6 + [False] * 3)

    def test_home_before_sign_in(self):
        for error, label in ((magenta.SignedOut, 'QR'), (magenta.NeedsPin, 'PIN')):
            self.api.media.side_effect = error('x')
            rows = self.open('')
            self.assertEqual([x[1]['action'] for x in rows], ['login', 'settings'])
            self.assertIn(label, rows[0][0])

    def test_home_during_an_outage(self):
        self.api.media.side_effect = magenta.Error('x')
        self.assertEqual(len(self.open('')), 9)
        self.gui.Dialog().notification.assert_called_once()

    def test_channels(self):
        self.api.channels.return_value = [dict(id='X1', title='ΕΡΤ1', logo='', genre='', replay=True, number=1,
                                               shows=[dict(start=0, title='Τώρα')])]
        for action in ('live', 'channels'):
            rows = self.open('action=' + action)
            self.assertEqual(rows, [('ΕΡΤ1', {'action': 'play', 'channel': 'X1'}, False)])
        self.api.channels.side_effect = magenta.SignedOut('x')
        self.assertEqual(self.open('action=channels'), [])
        self.gui.Dialog().notification.assert_not_called()

    def test_search(self):
        self.assertEqual(self.open('action=search'), [])
        command = self.kodi.executebuiltin.call_args.args[0]
        self.assertEqual(dict(parse_qsl(urlsplit(command[len('Container.Update('):-1]).query)),
                         {'action': 'vod', 'q': 'Lucky & Co'})
        self.api.vod_search.return_value = [
            dict(id='F1', title='Ταινία', series=False, poster='', plot=''), dict(id='S1', title='Σειρά', series=True, poster='', plot='')]
        rows = self.open('action=vod&q=x')
        self.assertEqual([(x[1], x[2]) for x in rows], [({'action': 'playvod', 'id': 'F1'}, False), ({'action': 'vod', 'title': 'S1'}, True)])
        self.api.vod_search.return_value = []
        self.assertEqual(self.open('action=vod&q=x'), [])
        self.gui.Dialog().notification.assert_called_once()

    def test_settings_page(self):
        self.assertEqual(self.open('action=settings'), [])
        self.addon.openSettings.assert_called_once()

    def test_play_uses_settings(self):
        (self.home / 'cdm' / 'libwidevinecdm.so').touch()
        for quality, height in (('', '1080p'), ('720p', '720p'), ('auto', None)):
            self.settings.update(quality=quality)
            self.open('action=play&channel=X1')
            handle, good, item = self.plugin.setResolvedUrl.call_args.args
            values = dict(c.args for c in item.setProperty.call_args_list)
            self.assertTrue(good)
            self.assertEqual(values.get('inputstream.adaptive.chooser_resolution_max'), height)
            self.helper.Helper().check_inputstream.assert_not_called()
        self.assertEqual(json.loads(self.props['magentagr.lock']), {'id': 'L'})

    def test_prefer_greek(self):
        self.open('action=settings')
        calls = []
        for sound, texts, voices, settings, expected in (
                ('eng', ['eng', 'gre'], ['eng', 'gre'], {}, [('text', 1), ('show', True)]),
                ('eng', [], ['eng', 'gre'], {}, [('voice', 1), ('show', False)]),  # like Disney Channel
                ('eng', [], ['eng', 'gre'], {'greek_sound': 'false'}, []),
                ('eng', ['gre'], ['eng', 'gre'], {'subtitles': 'false'}, [('voice', 1)]),
                ('gre', ['gre'], ['gre'], {}, [('show', False)]),
                ('eng', ['eng'], ['eng'], {}, []),
                ('eng', ['gre'], ['eng', 'gre'], {'subtitles': 'false', 'greek_sound': 'false'}, [])):
            calls.clear()
            self.settings.clear()
            self.settings.update(settings)
            tracks = lambda names: [dict(index=i, language=x) for i, x in enumerate(names)]
            answers = {'Player.GetActivePlayers': [{'type': 'video', 'playerid': 1}],
                       'Player.GetProperties': dict(currentaudiostream={'language': sound}, subtitles=tracks(texts),
                                                    audiostreams=tracks(voices))}
            self.kodi.executeJSONRPC = lambda text: json.dumps({'result': answers[json.loads(text)['method']]})
            self.kodi.Monitor().waitForAbort.return_value = False
            self.kodi.Player.return_value = Mock(
                getPlayingFile=lambda: 'https://x/a.mpd|h', getTime=lambda: 1,
                setSubtitleStream=lambda i: calls.append(('text', i)), setAudioStream=lambda i: calls.append(('voice', i)),
                showSubtitles=lambda on: calls.append(('show', on)))
            self.prefer_greek('https://x/a.mpd', lambda: True)
            self.assertEqual(calls, expected)

    def test_android_has_its_own_widevine(self):
        self.android, self.no_command = True, PermissionError
        self.open('action=play&channel=X1')
        handle, good, item = self.plugin.setResolvedUrl.call_args.args
        self.assertTrue(good)
        self.helper.Helper().check_inputstream.assert_not_called()
        self.assertEqual(dict(c.args for c in item.setProperty.call_args_list)['inputstream.adaptive.chooser_resolution_max'], '1080p')

    def test_missing_widevine(self):
        self.open('action=play&channel=X1')
        self.helper.Helper().check_inputstream.assert_called_once()
        self.assertFalse(self.plugin.setResolvedUrl.call_args.args[1])
        self.api.play.assert_not_called()


class Package(unittest.TestCase):
    def test_texts(self):
        used = {x.get(k) for x in ET.parse(ROOT / 'resources/settings.xml').iter() for k in ('label', 'help')} - {None}
        for language in ('en_gb', 'el_gr'):
            text = (ROOT / f'resources/language/resource.language.{language}/strings.po').read_text(encoding='utf-8')
            for number in used:
                self.assertIn(f'msgctxt "#{number}"', text)


if __name__ == '__main__':
    unittest.main()
