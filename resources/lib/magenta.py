"""Greek MagentaTV client: QR sign-in, channels, stream and licence lookup.

Pure standard library, no Kodi imports, so it can be tested on its own.
Uses the subscriber's own session. Playback is decrypted only by the system
Widevine module with a licence the service issues for that session.
"""
import base64
import hashlib
import html
import http.cookiejar
import json
import os
import re
import time
import urllib.error
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

UA = ('Mozilla/5.0 (X11; Linux aarch64) AppleWebKit/537.36 (KHTML, like Gecko) '
      'Chrome/140.0.0.0 Safari/537.36')
SITE = 'https://streaming.magentatv.gr'
API = 'https://mwapi-prod.magentatv.gr/api/v3.4/'
API_KEY = 'f7a232c5-305d-4985-8494-80e544d0c151'
MODEL = 'BrowserChrome'
CLIENT_VERSION = '58'
AUTH = 'https://auth.telekom.gr/realms/applications/protocol/openid-connect/auth'
REDIRECT = SITE + '/login/'
QR_POLL = 'https://account.telekom.gr/user-login'
SCHEDULE = 'https://www.magentatv.gr/api/channels/schedule'
ACCOUNT = 'http://access.auth.theplatform.com/data/Account/2703510745'
LICENSE = 'https://widevine.entitlement.eu.theplatform.com/wv/web/ModularDrm/getRawWidevineLicense'
QR_SECONDS = 115
VOD_PAGES = {'FILMS': 'Ταινίες', 'SERIES': 'Σειρές', 'DOCUMENTARIES': 'Ντοκιμαντέρ', 'KIDS': 'Παιδικά'}
MEDIA_SECONDS = 600
DOMAINS = ('magentatv.gr', 'cosmotetvott.gr', 'telekom.gr', 'theplatform.eu', 'theplatform.com')
SIGNED_OUT = {'NotAuthenticatedUser', 'Unauthorized', 'RetrieveHouseholdDataFailed',
              'HouseholdInformationRetrieval', 'NoHousehold', 'NoHoHProfile'}
MESSAGES = {
    'DeviceLimitReached': 'Έφτασες το όριο συσκευών. Αφαίρεσε μία από την επίσημη εφαρμογή MagentaTV.',
    'SuspendedSubscription': 'Η συνδρομή είναι σε αναστολή.',
    'NotExistingSubscriptions': 'Δεν βρέθηκε ενεργή συνδρομή MagentaTV στο Telekom ID.',
    'EuPortabilityAccessDenied': 'Η υπηρεσία δεν είναι διαθέσιμη από αυτή τη χώρα.',
    'IneligibleContent': 'Το κανάλι δεν περιλαμβάνεται στο πακέτο σου.',
    'ChannelBlocked': 'Το κανάλι είναι κλειδωμένο από τον γονικό έλεγχο.',
}


class Error(Exception):
    """A failure with text that is safe to show on screen."""


class SignedOut(Error):
    pass


class NeedsPin(Error):
    """The session is fine, but the profile must be opened on the TV."""


def best_height(throttled, wanted=''):
    """Fixed picture height. The automatic choice of InputStream Adaptive can stay on 240p on a fast line.

    On a Raspberry Pi, an under-voltage since boot (bit 16) means it drops to 600 MHz while playing, which is too
    slow for 1080p. throttled is None on other machines.
    """
    if wanted in ('auto', '720p', '1080p'):
        return wanted
    if throttled is None:
        return '1080p'
    try:
        return '720p' if int(throttled.split('=')[-1], 16) & 0x10000 else '1080p'
    except ValueError:
        return '720p'


def allowed(url):
    parts = urlsplit(url)
    host = parts.hostname or ''
    return (parts.scheme == 'https' and parts.username is None
            and any(host == d or host.endswith('.' + d) for d in DOMAINS))


def shape(value, depth=0):
    """Describe a response by key names only, so logs never hold tokens."""
    if isinstance(value, dict):
        if depth > 3:
            return '{…}'
        return '{' + ', '.join(f'{k}: {shape(v, depth + 1)}' for k, v in list(value.items())[:30]) + '}'
    if isinstance(value, list):
        return f'[{len(value)}× {shape(value[0], depth + 1)}]' if value else '[]'
    return type(value).__name__


def link(value, *names):
    for name in names:
        target = value.get(name) if isinstance(value, dict) else None
        if isinstance(target, dict) and isinstance(target.get('href'), str):
            return target
    return None


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, (dict, list)):
        for item in (value.values() if isinstance(value, dict) else value):
            yield from strings(item)


class Redirects(urllib.request.HTTPRedirectHandler):
    """Stop at the web player's callback, which carries the sign-in code."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if newurl.startswith(SITE + '/login'):
            return None
        if not allowed(newurl):
            raise Error('Μη αναμενόμενη ανακατεύθυνση.')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class Client:
    def __init__(self, folder, log=lambda text: None, choose=None, ask_pin=None):
        self.choose, self.ask_pin = choose, ask_pin
        self.folder = Path(folder)
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.folder, 0o700)
        self.log = log
        self.cookie_file = self.folder / 'cookies.txt'
        self.before_stream = lambda: None
        self.state_file = self.folder / 'state.json'
        self.jar = http.cookiejar.LWPCookieJar()
        try:
            self.jar.load(str(self.cookie_file), ignore_discard=True, ignore_expires=False)
        except (OSError, http.cookiejar.LoadError):
            pass
        try:
            self.state = json.loads(self.state_file.read_text())
        except (OSError, ValueError):
            self.state = {}
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar), Redirects())

    # Private storage

    def save(self):
        for target, write in ((self.cookie_file, lambda p: self.jar.save(p, ignore_discard=True)),
                              (self.state_file, lambda p: Path(p).write_text(json.dumps(self.state)))):
            temporary = target.with_suffix('.new')
            os.close(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600))
            os.chmod(temporary, 0o600)
            write(str(temporary))
            os.replace(temporary, target)

    def clear(self):
        self.jar.clear()
        self.state = {k: v for k, v in self.state.items() if k == 'device'}
        self.save()

    def device(self):
        if 'device' not in self.state:
            self.state['device'] = str(uuid.uuid4())
            self.save()
        return self.state['device']

    # Transport

    def fetch(self, url, data=None, headers=None, timeout=15):
        if not allowed(url):
            raise Error('Μη επιτρεπτή διεύθυνση.')
        request = urllib.request.Request(url, data=data, headers={'User-Agent': UA, **(headers or {})})
        try:
            with self.opener.open(request, timeout=timeout) as response:
                return response.status, response.headers, response.read()
        except urllib.error.HTTPError as error:
            with error:
                return error.code, error.headers, error.read()
        except OSError as error:
            raise Error('Δεν υπάρχει σύνδεση με την υπηρεσία.') from error

    def call(self, url, body=None, method=None):
        """Call the middleware. It reports failures as {"code": …}."""
        data = None
        if body is not None or method == 'POST':
            data = json.dumps(body or {}).encode()
        path = urlsplit(url).path
        # Asking for a stream address sometimes fails once with 500 and works right after. Nothing else is repeated.
        for wait in ((1, 2, 0) if '/catalog/plays/' in path else (0,)):
            status, _, raw = self.fetch(url, data, {'Content-Type': 'text/plain', 'Accept': 'application/json',
                                                   'Origin': SITE, 'Referer': SITE + '/'})
            if status < 500 or not wait:
                break
            self.log(f'{path}: HTTP {status}, trying again')
            time.sleep(wait)
        try:
            result = json.loads(raw)
        except ValueError:
            raise Error(f'Απρόσμενη απάντηση ({status}).') from None
        code = result.get('code') if isinstance(result, dict) else None
        if code in SIGNED_OUT:
            raise SignedOut('Χρειάζεται σύνδεση.')
        if status >= 400 or code in MESSAGES:
            self.log(f'{path}: HTTP {status}, code {code}')
            raise Error(MESSAGES.get(code) or ('Πρόσκαιρο πρόβλημα στο MagentaTV. Δοκίμασε ξανά σε λίγο.' if status >= 500
                                               else f'Η υπηρεσία απάντησε: {code or status}'))
        return result

    # QR sign-in, the same official flow as the web player

    def qr_begin(self):
        self.jar.clear()
        query = urlencode(dict(client_id='cosmotetvweb', response_type='code', qrCode='true',
                               scope='openid email profile', redirect_uri=REDIRECT))
        _, _, raw = self.fetch(AUTH + '?' + query)
        page = raw.decode('utf-8', 'replace')
        code = re.search(r'drawQRCode\(\s*"([^"]+)"\s*,\s*"([^"]+)"\s*\)', page)
        form = re.search(r'<form\b[^>]*\bid="kc-form-login"[^>]*>', page)
        action = form and re.search(r'\baction="([^"]+)"', form[0])
        if not code or not action:
            raise Error('Άλλαξε η σελίδα σύνδεσης της Telekom.')
        fields = {}
        for tag in re.findall(r'<input\b[^>]*>', page[form.end():].split('</form>')[0]):
            name = re.search(r'\bname="([^"]+)"', tag)
            value = re.search(r'\bvalue="([^"]*)"', tag)
            if name:
                fields[html.unescape(name[1])] = html.unescape(value[1]) if value else ''
        return dict(text=code[1], key=code[2], fields=fields,
                    action=urljoin(AUTH, html.unescape(action[1])), expires=time.time() + QR_SECONDS)

    def qr_poll(self, session):
        """True once the phone approved the sign-in and this client has a session."""
        query = urlencode(dict(p_p_id='CosmoteLogin_INSTANCE_XQ2b6cwTiH8w', p_p_lifecycle=2,
                               p_p_state='normal', p_p_mode='view', p_p_resource_id='doPolling',
                               p_p_cacheability='cacheLevelPage', key=session['key']))
        origin = 'https://auth.telekom.gr'
        _, _, raw = self.fetch(QR_POLL + '?' + query, headers={'Origin': origin, 'Referer': origin + '/'})
        try:
            answer = json.loads(raw)
        except ValueError:
            return False
        if not isinstance(answer, dict) or not answer.get('guid'):
            return False
        fields = dict(session['fields'], formSubmitType='qrCodeScanned',
                      otp=answer.get('otp') or '', guid=answer['guid'])
        status, headers, _ = self.fetch(session['action'], urlencode(fields).encode(),
                                        {'Origin': origin, 'Referer': origin + '/',
                                         'Content-Type': 'application/x-www-form-urlencoded'})
        target = urlsplit(headers.get('Location') or '')
        code = (parse_qs(target.query).get('code') or parse_qs(target.fragment).get('code') or [''])[0]
        if not code:
            self.log(f'sign-in form: HTTP {status}, no code in callback')
            raise Error('Το QR σαρώθηκε αλλά η Telekom ζήτησε επιπλέον βήμα.')
        # The exchange needs the device cookie that the root call sets.
        self.root()
        self.call(API + 'users/auth/keycloak/exchange', {'code': code, 'redirectUri': REDIRECT})
        for name in ('media', 'menu'):
            self.state.pop(name, None)
        self.save()
        return True

    # Session

    def root(self):
        return self.call(API + 'content/root?' + urlencode(dict(
            apiKey=API_KEY, useAliasCookie='true', udid=self.device(), model=MODEL,
            language='el', clientVersion=CLIENT_VERSION)))

    def menu(self):
        """Follow subscriber and profile choices to the signed-in menu."""
        start = link(self.root(), 'start')
        if not start:
            raise Error('Άλλαξε το API της υπηρεσίας.')
        state = self.call(start['href'])
        for _ in range(6):
            if link(state, 'getChannelsMedia'):
                # Remembered so an open profile does not ask for its PIN again.
                self.state['menu'] = {'getChannelsMedia': state['getChannelsMedia']}
                self.save()
                return state
            if 'guestLogin' in state:
                raise SignedOut('Χρειάζεται σύνδεση.')
            if state.get('activateAction'):
                raise Error('Η συνδρομή ζητά ενεργοποίηση πάσου. Κάνε την από την επίσημη εφαρμογή.')
            for group, remembered in (('availableSubscribers', 'subscriber'), ('availableProfiles', 'profile')):
                options = state.get(group)
                if options:
                    state = self.select(options, remembered)
                    break
            else:
                target = link(state, 'menu', 'getMenu', 'continue')
                if not target:
                    self.log('unknown sign-in step: ' + shape(state))
                    raise Error('Άγνωστο βήμα σύνδεσης. Δες το kodi.log.')
                state = self.follow(target)
        raise Error('Η σύνδεση δεν ολοκληρώθηκε.')

    def follow(self, target, body=None):
        return self.call(target['href'], body, target.get('http:method'))

    def select(self, options, remembered):
        def name(option):
            return str(option.get('title') or option.get('displayName') or option.get('name') or '?')
        names = [name(option) for option in options]
        index = 0
        if len(options) > 1:
            if self.state.get(remembered) in names:
                index = names.index(self.state[remembered])
            elif self.choose:
                index = self.choose('Συμβόλαιο' if remembered == 'subscriber' else 'Προφίλ', names)
                if index is None or index < 0:
                    raise Error('Ακυρώθηκε.')
            else:
                raise NeedsPin('Διάλεξε προφίλ στην τηλεόραση.')
        self.state[remembered] = names[index]
        option = options[index]
        if link(option, 'switchProfile'):
            locked = str(option.get('pinAction')).lower() == 'true'
            return self.call(option['switchProfile']['href'], {'pin': self.pin(option) if locked else ''})
        target = link(option, 'select')
        if not target:
            self.log(f'unknown {remembered}: ' + shape(option))
            raise Error('Άγνωστη μορφή προφίλ. Δες το kodi.log.')
        return self.follow(target)

    def pin(self, option):
        """Have the owner type the profile PIN. It is checked by the service and never stored."""
        for attempt in range(3):
            value = self.ask_pin(attempt > 0) if self.ask_pin else ''
            if not value:
                break
            check = link(option, 'validatePin')
            if not check:
                return value
            answer = self.call(check['href'], {'pin': value})
            if all(str(answer.get(key)).lower() == 'true' for key in ('success', 'valid')):
                return value
        raise NeedsPin('Χρειάζεται το PIN του προφίλ στην τηλεόραση.')

    def sign_out(self):
        try:
            target = link(self.root(), 'logout')
            if target:
                self.follow(target, {})
        except Error:
            pass
        finally:
            self.clear()

    # Channels

    def media(self, refresh=False):
        """Entitled channels with the playback token, cached privately for ten minutes."""
        cached = self.state.get('media')
        if cached and not refresh and time.time() < cached['expires']:
            return cached
        menu = self.state.get('menu')
        try:
            answer = menu and self.call(menu['getChannelsMedia']['href'], self.device_body())
        except SignedOut:
            answer = None
        if not answer:
            answer = self.call(self.menu()['getChannelsMedia']['href'], self.device_body())
        channels = {}
        for entry in answer.get('entries') or []:
            guid = (entry.get('channel') or {}).get('guid')
            url = next((s for s in strings(entry) if 'theplatform' in s and '/s/' in s and
                        allowed(s.replace('http://', 'https://', 1))), None)
            if guid and url:
                channels[guid] = url.replace('http://', 'https://', 1)
        if not channels or not answer.get('token'):
            self.log('channel media: ' + shape(answer))
            raise Error('Δεν επιστράφηκαν κανάλια για αυτή τη συνδρομή.')
        self.state['media'] = dict(channels=channels, token=answer['token'],
                                   expires=time.time() + MEDIA_SECONDS)
        self.save()
        return self.state['media']

    def device_body(self):
        return {'device': {'type': 'Linux', 'name': 'Linux - Chrome', 'hardwareId': self.device(),
                           'osVersion': 'Linux'},
                'selectorParameters': {'format': 'SMIL', 'tracking': True, 'formats': 'MPEG-DASH'}}

    def schedule(self, hours=3):
        """Public listings: channel names, logos, current and next programme."""
        now = int(time.time())
        status, _, raw = self.fetch(SCHEDULE + '?' + urlencode(
            {'locale': 'el', 'from': now, 'to': now + hours * 3600}), timeout=20)
        try:
            rows = json.loads(raw)['stripes']['channels']
        except (ValueError, KeyError, TypeError):
            raise Error(f'Μη διαθέσιμο πρόγραμμα ({status}).') from None
        result = []
        for row in rows:
            if row.get('type') != 'channel' or row.get('isTestChannel') or not row.get('guid'):
                continue
            shows = [x for x in row.get('items') or [] if stamp(x.get('endTime')) > now]
            shows.sort(key=lambda x: stamp(x.get('startTime')))
            result.append(dict(id=row['guid'], title=row.get('title') or row['guid'], number=row.get('number'),
                               logo=(row.get('logos') or {}).get('square') or '',
                               shows=[dict(title=x.get('title') or '', start=stamp(x.get('startTime')),
                                           end=stamp(x.get('endTime')), replay=False) for x in shows[:2]]))
        return result

    def signs(self):
        """Channel id to call sign, which the signed-in guide uses. Kept for a day."""
        entitled = self.media()['channels']
        known = self.state.get('signs')
        if not known or time.time() > known['expires'] or not set(entitled) <= set(known['map']):
            rows = self.call(API + 'epg/tv/channels/el?' + urlencode({'device': MODEL})).get('channels') or []
            known = dict(expires=time.time() + 86400, map={**dict.fromkeys(entitled, ''), **{
                row['guid']: row.get('callSign') or '' for row in rows if row.get('guid')}})
            self.state['signs'] = known
            self.save()
        return {guid: known['map'][guid] for guid in entitled if known['map'][guid]}

    def listings(self, start, stop, signs):
        url = API + 'epg/listings/el?' + urlencode({'from': int(start), 'to': int(stop), 'callSigns': '|'.join(signs)})
        return self.signed(url).get('channels') or []

    def signed(self, url):
        """Read a page that needs the open profile. Open it once more if the session went idle."""
        try:
            return self.call(url)
        except SignedOut:
            self.media(refresh=True)
            return self.call(url)

    def guide(self):
        """Every entitled channel with category, replay support, current and next programme."""
        now, result = int(time.time()), []
        for row in self.listings(now, now + 5400, self.signs().values()):
            shows = sorted((x for x in row.get('items') or [] if stamp(x.get('endTime')) > now),
                           key=lambda x: stamp(x.get('startTime')))
            result.append(dict(id=row['guid'], title=row.get('title') or row['guid'], number=row.get('number'),
                               logo=(row.get('logos') or {}).get('square') or '', genre=row.get('genre') or '',
                               replay=bool(row.get('catchupHours')),
                               shows=[dict(title=x.get('title') or '', start=stamp(x.get('startTime')),
                                           end=stamp(x.get('endTime')), replay=bool(x.get('availableForCatchup')))
                                      for x in shows[:3]]))
        if not result:
            raise Error('Μη διαθέσιμο πρόγραμμα.')
        return sorted(result, key=lambda row: row['number'] or 9999)

    def programmes(self, guid, day):
        """One local calendar day of a channel. Day 0 is today, -7 the oldest replay day."""
        sign = self.signs().get(guid)
        if not sign or not -7 <= day <= 1:
            raise Error('Μη διαθέσιμο πρόγραμμα.')
        date = time.localtime()
        first, last = (int(time.mktime((date.tm_year, date.tm_mon, date.tm_mday + day + n, 0, 0, 0, 0, 0, -1)))
                       for n in (0, 1))
        now, result = time.time(), {}
        for row in self.listings(first, last - 1, [sign]):
            for x in row.get('items') or []:
                start, end = stamp(x.get('startTime')), stamp(x.get('endTime'))
                if x.get('guid') and first <= start < last or start < first < end:
                    result[start] = dict(id=x['guid'], title=x.get('title') or '', start=start, end=end,
                                         plot=(x.get('description') or '')[:400],
                                         replay=bool(x.get('availableForCatchup') and start < now
                                                     and now < (stamp(x.get('expirationDate')) or 0)))
        return [result[start] for start in sorted(result)]

    def channels(self):
        entitled = self.media()['channels']
        try:
            rows = self.guide()
        except (SignedOut, NeedsPin):
            raise
        except Error as error:
            self.log(f'guide: {error}')
            rows = [dict(row, genre='', replay=False) for row in self.schedule()]
        rows = [row for row in rows if row['id'] in entitled]
        names = {row['id']: row['title'] for row in rows}
        if names != self.state.get('names'):
            self.state['names'] = names
            self.save()
        return rows

    # Playback

    def play(self, guid):
        media = self.media()
        for attempt in (0, 1):
            if guid not in media['channels']:
                raise Error('Το κανάλι δεν περιλαμβάνεται στο πακέτο σου.')
            status, raw = self.smil(media['channels'][guid], media['token'])
            if status in (401, 403) and not attempt:
                media = self.media(refresh=True)
                continue
            break
        return self.stream(raw, status, media['token'], guid, 'live')

    def play_programme(self, guid, programme, start):
        """Replay a finished programme, or start the current one from its beginning."""
        sign = self.signs().get(guid)
        items = [x for row in (self.listings(start, start + 60, [sign]) if sign else [])
                 for x in row.get('items') or [] if x.get('guid') == programme and stamp(x.get('startTime')) == start]
        if not items or not link(items[0], 'play'):
            raise Error('Η εκπομπή δεν βρέθηκε.')
        item = items[0]
        if not item.get('availableForCatchup'):
            raise Error('Η εκπομπή δεν διατίθεται για replay.')
        answer = self.call(item['play']['href'], self.device_body())
        if answer.get('programExceedsParentalRating'):
            raise Error('Η εκπομπή ξεπερνά το όριο γονικού ελέγχου του προφίλ.')
        entries = {x.get('type'): x.get('signedPublicUrl') for x in answer.get('entries') or []}
        finished = stamp(item.get('endTime')) <= time.time()
        kind = 'CATCHUP' if finished else 'STARTOVER'
        if not entries.get(kind):
            kind = 'STARTOVER' if finished else 'CATCHUP'
        if not entries.get(kind) or not answer.get('token'):
            self.log('replay: ' + shape(answer))
            raise Error('Η υπηρεσία δεν έδωσε ροή για αυτή την εκπομπή.')
        status, raw = self.smil(entries[kind].replace('http://', 'https://', 1), answer['token'])
        stream = self.stream(raw, status, answer['token'], guid, 'replay' if finished else 'startover')
        return dict(stream, show=item.get('title') or '', start=start, programme=programme)

    # Films and series of the subscription. Rentals and purchases are left out everywhere.

    def vod_rows(self, page):
        if page not in VOD_PAGES:
            raise Error('Άγνωστη ενότητα.')
        answer = self.signed(f'{API}reco/pages/{page}/el?' + urlencode(dict(
            isTV='False', isHome='False', isKidsHome='False', device=MODEL)))
        rows = {}
        for ribbon in answer.get('ribbons') or []:
            more = (ribbon.get('explore') or {}).get('more') or {}
            url = more.get('href') or (ribbon.get('getItemsUrl') or {}).get('href')
            title, extra = (str(ribbon.get(k) or '').strip() for k in ('title', 'appendRightOfTitle'))
            # Personal rows append the profile name. Genre rows append the genre to a bare "Δες".
            if extra and ribbon.get('type') != 'RECOMMENDATIONS' and 'για εσένα' not in title.lower():
                title = extra if title == 'Δες' else f'{title} {extra}'
            if url and title:
                key = hashlib.sha256(title.encode()).hexdigest()[:12]
                rows.setdefault(key, dict(id=key, title=title, url=url))
        return list(rows.values())

    def vod_items(self, page, key, part=0):
        row = next((x for x in self.vod_rows(page) if x['id'] == key), None)
        if not row:
            raise Error('Η κατηγορία δεν υπάρχει πια.')
        url, size = row['url'], 0
        found = parse_qs(urlsplit(url).query, keep_blank_values=True)
        if 'mpxMin' in found and 'mpxMax' in found:
            first, last = int(found['mpxMin'][0]), int(found['mpxMax'][0])
            size = last - first + 1
            found.update(mpxMin=[first + part * size], mpxMax=[last + part * size])
            url = url.split('?')[0] + '?' + urlencode(found, doseq=True)
        elif part:
            return []
        items = self.signed(url).get('items') or []
        result = self.titles(items)
        if result and size and len(items) >= size:
            result[-1]['more'] = True
        return result

    def vod_search(self, text):
        return self.titles(self.signed(API + 'catalog/search/el?' + urlencode(
            {'q': text, 'filterBy': 'vod', 'max': 60})).get('items') or [])

    @staticmethod
    def paid(item):
        return bool(item.get('isTVOD') or item.get('isEST'))

    def titles(self, items):
        result = {}
        for x in items:
            # A series may only be playable through its episodes.
            if (x.get('guid') and x.get('type') in ('movie', 'series', 'episode', 'other')
                    and (link(x, 'play') or x['type'] == 'series') and not self.paid(x) and not x.get('channelGuid')):
                result.setdefault(x['guid'], self.title(x))
        return list(result.values())

    @staticmethod
    def title(x):
        art = x.get('posters') or x.get('thumbnails') or {}
        return dict(id=x['guid'], title=x.get('title') or '', series=x.get('type') == 'series', year=x.get('year'),
                    minutes=round((x.get('duration') or 0) / 60), rating=(x.get('rating') or '').upper(),
                    poster=art.get('medium') or art.get('small') or '', plot=(x.get('description') or '')[:900])

    def details(self, guid):
        return self.signed(API + 'catalog/details/el?' + urlencode({'guid': guid, 'isEPG': 'False'}))

    def vod_title(self, guid):
        """One title with, for series, every episode by season."""
        x = self.details(guid)
        if not x.get('guid') or self.paid(x):
            raise Error('Ο τίτλος δεν περιλαμβάνεται στη συνδρομή.')
        result = dict(self.title(x), genres=[g for g in x.get('genres') or [] if isinstance(g, str)][:3], episodes=[])
        for season in x.get('seasons') or []:
            for e in season.get('episodes') or []:
                if e.get('guid') and link(e, 'play') and not self.paid(e):
                    result['episodes'].append(dict(
                        id=e['guid'], title=e.get('title') or '', season=season.get('seasonNumber') or 0,
                        number=e.get('episodeNumber') or 0, minutes=round((e.get('duration') or 0) / 60),
                        plot=(e.get('description') or '')[:300]))
        return result

    def play_vod(self, guid):
        item = self.details(guid)
        if item.get('guid') != guid or not link(item, 'play') or self.paid(item):
            raise Error('Ο τίτλος δεν περιλαμβάνεται στη συνδρομή.')
        answer = self.call(item['play']['href'], self.device_body())
        if answer.get('programExceedsParentalRating'):
            raise Error('Ο τίτλος ξεπερνά το όριο γονικού ελέγχου του προφίλ.')
        url = next((x.get('signedPublicUrl') for x in answer.get('entries') or [] if x.get('type') == 'VOD'), None)
        if not url or not answer.get('token'):
            self.log('vod: ' + shape(answer))
            raise Error('Ο τίτλος δεν περιλαμβάνεται στη συνδρομή.')
        status, raw = self.smil(url.replace('http://', 'https://', 1), answer['token'])
        return dict(self.stream(raw, status, answer['token'], '', 'vod'), title=item.get('title') or '', vod=guid)

    def smil(self, url, token):
        # The new stream takes its slot here, so the previous one is given back now and not earlier.
        self.before_stream()
        wanted = {k: v for k, v in (('format', 'SMIL'), ('formats', 'MPEG-DASH'), ('tracking', 'true'))
                  if k not in parse_qs(urlsplit(url).query)}
        if wanted:
            url += ('&' if '?' in url else '?') + urlencode(wanted)
        basic = base64.b64encode((':' + token).encode()).decode()
        status, _, raw = self.fetch(url, headers={'Authorization': 'Basic ' + basic, 'Origin': SITE,
                                                  'Referer': SITE + '/'})
        return status, raw

    def save_subtitles(self, tracks):
        """Download to files named by language, because Kodi reads the language from the name."""
        folder = self.folder / 'subtitles'
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        for old in folder.iterdir():
            old.unlink()
        paths, limit = [], time.monotonic() + 8
        # Greek first. The film must not wait long for the rest.
        for track in sorted(tracks, key=lambda x: x['language'].split('-')[0] not in GREEK):
            if time.monotonic() > limit:
                break
            try:
                status, _, raw = self.fetch(track['url'], headers={'Origin': SITE, 'Referer': SITE + '/'}, timeout=5)
            except Error as error:
                self.log(f'subtitles: {error}')
                continue
            language = re.sub('[^a-z]', '', track['language'].split('-')[0])[:3] or 'und'
            path = folder / f"MagentaTV{'-CC' if track['hearing'] else ''}.{language}.{track['ending']}"
            if status == 200 and raw:
                path.write_bytes(raw)
                paths.append(str(path))
        return paths

    def stream(self, raw, status, token, guid, kind):
        stream = parse_smil(raw, status)
        if kind == 'vod' and not stream['subtitles']:
            # Names only, to recognise a format that is not handled yet.
            self.log('no subtitle files, types: ' + ' '.join(sorted(set(re.findall(
                r'<(?:textstream|ref|video)\b[^>]*?\btype="([^"]{1,60})"', raw.decode(errors='replace'))))))
        return dict(stream, kind=kind, title=self.state.get('names', {}).get(guid, ''),
                    license=LICENSE + '?' + urlencode(dict(
                        schema='1.0', releasePid=stream['pid'], account=ACCOUNT, token=token)))

    def lock(self, lock, action):
        """Keep or release the service's own simultaneous-stream lock."""
        url = lock['url'] + '/web/Concurrency/' + action + '?' + urlencode(dict(
            _clientId=lock['client'], _id=lock['id'], _sequenceToken=lock['sequence'],
            _encryptedLock=lock['lock'], form='json', schema='1.0'))
        status, _, raw = self.fetch(url, headers={'Origin': SITE, 'Referer': SITE + '/'})
        try:
            answer = json.loads(raw)
        except ValueError:
            raise Error(f'Concurrency {status}') from None
        if action == 'unlock':
            return None
        if answer.get('isException') or 'updateResponse' not in answer:
            raise Error('Η υπηρεσία τερμάτισε τη ροή (όριο ταυτόχρονων συσκευών).')
        fresh = answer['updateResponse']
        return dict(lock, id=fresh['id'], sequence=fresh['sequenceToken'], lock=fresh['encryptedLock'])


def stamp(text):
    match = re.fullmatch(r'(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.\d+)?(?:Z|\+00:00)', text or '')
    if not match:
        return 0
    import calendar
    return calendar.timegm(time.strptime(match[1], '%Y-%m-%dT%H:%M:%S'))


SUBTITLE_TYPES = {'text/vtt': 'vtt', 'text/webvtt': 'vtt', 'text/srt': 'srt', 'application/x-subrip': 'srt'}
GREEK = ('el', 'ell', 'gre', 'el-gr')


def parse_subtitles(root):
    """Subtitle files that films carry next to the video. Channels have theirs inside the stream."""
    result = {}
    for node in root.iter():
        source, kind = node.get('src') or '', (node.get('type') or '').split(';')[0].strip().lower()
        if node.tag.rsplit('}', 1)[-1] != 'textstream' and kind not in SUBTITLE_TYPES:
            continue
        source = source.replace('http://', 'https://', 1)
        ending = SUBTITLE_TYPES.get(kind) or urlsplit(source).path.rsplit('.', 1)[-1].lower()
        language = (node.get('lang') or node.get('{http://www.w3.org/XML/1998/namespace}lang') or '').lower()
        if ending in ('vtt', 'srt') and allowed(source):
            hearing = (node.get('closedCaptions') or '').lower() == 'true'
            # The same track is often offered in both formats. One is enough.
            result.setdefault((language, hearing), dict(url=source, language=language, ending=ending, hearing=hearing))
    return list(result.values())


def greek_track(audio, tracks):
    """The Greek one of Kodi's subtitle or sound tracks when the sound is foreign, else None."""
    if not audio or audio.lower() in GREEK:
        return None
    return next((x['index'] for x in tracks if (x.get('language') or '').lower() in GREEK), None)


def parse_smil(raw, status=200):
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        raise Error(f'Μη διαθέσιμη ροή ({status}).') from None

    def every(name):
        return [node for node in root.iter() if node.tag.rsplit('}', 1)[-1] == name]
    meta = {node.get('name'): node.get('content') or '' for node in every('meta')}
    for ref in every('ref'):
        params = {node.get('name'): node.get('value') or '' for node in ref}
        if params.get('isException') == 'true':
            kind = params.get('exception') or ref.get('title') or ''
            if 'Concurrency' in kind:
                raise Error('Παίζει ήδη σε όσες συσκευές επιτρέπει η συνδρομή.')
            raise Error((ref.get('abstract') or kind or 'Η υπηρεσία αρνήθηκε τη ροή.')[:200])
    for node in every('ref') + every('video'):
        source = (node.get('src') or '').replace('http://', 'https://', 1)
        tracking = next((x.get('value') or '' for x in node if x.get('name') == 'trackingData'), '')
        pid = next((part[4:] for part in tracking.split('|') if part.startswith('pid=')), '')
        if source and pid:
            result = dict(url=source, pid=pid, lock=None, subtitles=parse_subtitles(root))
            service = meta.get('concurrencyServiceUrl', '').replace('http://', 'https://', 1)
            if allowed(service):
                result['lock'] = dict(url=service.rstrip('/'), id=meta.get('lockId', ''), client='webtvPlayer',
                                      sequence=meta.get('lockSequenceToken', ''), lock=meta.get('lock', ''),
                                      interval=max(10, int(re.sub(r'\D', '', meta.get('updateLockInterval', '')) or 60)))
            return result
    raise Error('Η απάντηση δεν είχε ροή DASH.')
