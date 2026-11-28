#!/usr/bin/env python3
"""Encyclopedia search, title lookup, redirects, and article styling.

  PYTHONDONTWRITEBYTECODE=1 <venv python> -B app/tests/test_encyclopedias.py [-v]

Uses tiny encyclopedias written in a temporary folder (skipped if libzim.writer is absent). Never packaged."""
import io, json, os, shutil, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'app'), str(HERE)]
import fixture  # noqa: E402
DATA = fixture.ensure()
os.environ['LASTBOOK_DATA'] = str(DATA)
os.environ['SURVIVAL_MODEL_BASE'] = 'http://127.0.0.1:9'
os.environ['SURVIVAL_DISABLE_INDEX_WATCH'] = '1'
sys.modules['onnxruntime'] = None
from engine import library, saved_pages  # noqa: E402
import server  # noqa: E402

try:
    from libzim.writer import Creator, Hint, Item, StringProvider
    HAS_WRITER = True
except Exception:
    HAS_WRITER = False


class _Sock:
    def __init__(self, raw):
        self.raw, self.out = raw, bytearray()

    def makefile(self, mode, buffering=-1):
        return io.BufferedReader(io.BytesIO(self.raw))

    def settimeout(self, t):
        pass

    def sendall(self, b):
        self.out += bytes(b)

    def getsockname(self):
        return ('127.0.0.1', 0)

    def shutdown(self, how):
        pass

    def close(self):
        pass


def ask(target):
    sock = _Sock(f'GET {target} HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n'.encode())
    server.Handler(sock, ('127.0.0.1', 0), None)
    head, _, rest = bytes(sock.out).partition(b'\r\n\r\n')
    first, *more = head.decode('latin-1').split('\r\n')
    status = int(first.split()[1])
    headers = {k.lower(): v.strip() for line in more if ':' in line for k, v in [line.split(':', 1)]}
    return status, headers, rest


def write_zim(path, mainpath, pages, redirects=()):
    """Writes a tiny indexed ZIM file for tests."""
    class Page(Item):
        def __init__(self, p, title, body):
            super().__init__()
            self._p, self._t, self._b = p, title, body

        def get_path(self):
            return self._p

        def get_title(self):
            return self._t

        def get_mimetype(self):
            return 'text/html; charset=utf-8'

        def get_contentprovider(self):
            return StringProvider(self._b)

        def get_hints(self):
            return {Hint.FRONT_ARTICLE: True}

    c = Creator(path).config_indexing(True, 'eng')
    if hasattr(c, 'config_verbose'):
        c.config_verbose(False)
    with c:
        c.set_mainpath(mainpath)
        for p, title, body in pages:
            c.add_item(Page(p, title, body))
        for p, title, target in redirects:
            c.add_redirection(p, title, target, {Hint.FRONT_ARTICLE: True})


class ArticleLook(unittest.TestCase):
    def test_article_look_hides_wiki_furniture_and_pads_gutters(self):
        html = b'<!doctype html><html><head><title>Test</title></head><body><div id="contentSub"><div class="subpages">&lt; User:Kiwix</div></div></body></html>'
        out = saved_pages.article_look(html)
        self.assertIn(b'id="lb-article"', out)
        self.assertIn(b'#contentSub', out)
        self.assertIn(b'.subpages', out)
        self.assertIn(b'--lb-gutter-l', out)
        self.assertIn(b'.lb-paper', out)
        self.assertNotIn(b'id="lb-front"', out)

    def test_front_page_adds_front_look_without_touching_ordinary_articles(self):
        html = b'<html><head></head><body><h1 id="firstHeading">Main Page</h1></body></html>'
        front = saved_pages.article_look(html, front=True)
        plain = saved_pages.article_look(html, front=False)
        self.assertIn(b'id="lb-front"', front)
        self.assertIn(b'#firstHeading', front)
        self.assertNotIn(b'id="lb-front"', plain)


@unittest.skipUnless(HAS_WRITER, 'needs libzim.writer to build tiny test encyclopedias')
class SearchAndServe(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix='lb-zim-test-'))
        cls.cols = cls.tmp / 'collections'
        cls.cols.mkdir()
        write_zim(
            cls.cols / 'wikipedia_mini.zim',
            'Landing',
            [
                ('Landing', 'User:Test/Landing', '<html><head><title>Landing</title></head><body><h1 id="firstHeading">User:Test/Landing</h1><p>Welcome</p></body></html>'),
                ('London', 'London', '<html><head><title>London</title></head><body><h1 id="firstHeading">London</h1><p>Capital city on the Thames.</p></body></html>'),
                ('Thames_Notes', 'Notes about rivers', '<html><head><title>Notes</title></head><body><p>' + ('London ' * 30) + 'is mentioned often here.</p></body></html>'),
                ('United_Kingdom', 'United Kingdom', '<html><head><title>United Kingdom</title></head><body><h1 id="firstHeading">United Kingdom</h1><p>An island country.</p></body></html>'),
            ],
            redirects=[
                ('UK', 'UK', 'United_Kingdom'),
                ('London_Bridge', 'London Bridge', 'London'),
                ('london_alias', 'london', 'London'),
            ],
        )
        write_zim(
            cls.cols / 'mdwiki_mini.zim',
            'Intro',
            [
                ('Intro', 'Intro', '<html><head><title>Intro</title></head><body><h1 id="firstHeading">Intro</h1><p>Medical start.</p></body></html>'),
                ('Tetanus', 'Tetanus', '<html><head><title>Tetanus</title></head><body><h1 id="firstHeading">Tetanus</h1><p>Bacterial infection from wounds.</p></body></html>'),
            ],
        )
        # AppleDouble sidecar left by macOS on exFAT: must never be opened as a ZIM
        (cls.cols / '._wikipedia_mini.zim').write_bytes(b'\x00\x05\x16\x07' + b'\0' * 80)

    @classmethod
    def tearDownClass(cls):
        with library.ZIM_LOCK:
            library.ZIMS.clear()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.p_root = mock.patch.object(library, 'ROOT', self.tmp)
        self.p_zims = mock.patch.dict(library.ZIMS, {}, clear=True)
        self.p_root.start()
        self.p_zims.start()
        self.addCleanup(self.p_zims.stop)
        self.addCleanup(self.p_root.stop)

    def test_exact_title_comes_before_fulltext_mentions(self):
        hits = library.zim_search('london', part='best')
        self.assertTrue(hits)
        self.assertEqual((hits[0]['title'], hits[0]['match'], hits[0]['collection']), ('London', 'title', 'wikipedia_mini'))
        self.assertIn(('Notes about rivers', 'text'), [(h['title'], h['match']) for h in hits])

    def test_short_acronym_redirect_finds_target_article(self):
        hits = library.zim_search('uk', part='best')
        self.assertTrue(hits)
        self.assertEqual((hits[0]['title'], hits[0]['match']), ('United Kingdom', 'title'))

    def test_title_suggestions_mark_aliases_with_leads(self):
        hits = library.zim_search('london', only='wikipedia_mini.zim', part='titles')
        by_title = {h['title']: h for h in hits}
        self.assertIn('London', by_title)
        self.assertEqual(by_title['London']['match'], 'titles')
        self.assertNotIn('leads', by_title['London'])
        if 'London Bridge' in by_title:
            self.assertEqual(by_title['London Bridge'].get('leads'), 'London')

    def test_zim_filter_restricts_to_one_encyclopedia(self):
        status, _, body = ask('/api/collection-search?q=tetanus&zim=wikipedia_mini.zim&part=best')
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), [])
        status, _, body = ask('/api/collection-search?q=tetanus&zim=mdwiki_mini.zim&part=best')
        self.assertEqual(status, 200)
        got = json.loads(body)
        self.assertEqual(len(got), 1)
        self.assertEqual((got[0]['title'], got[0]['collection'], got[0]['match']), ('Tetanus', 'mdwiki_mini', 'title'))

    def test_front_page_served_with_front_look_and_ordinary_article_without(self):
        status, headers, _ = ask('/zim/wikipedia_mini.zim/')
        self.assertEqual(status, 302)
        self.assertEqual(headers.get('location'), '/zim/wikipedia_mini.zim/Landing')
        status, _, front = ask('/zim/wikipedia_mini.zim/Landing')
        self.assertEqual(status, 200)
        self.assertIn(b'id="lb-article"', front)
        self.assertIn(b'id="lb-front"', front)
        status, _, article = ask('/zim/wikipedia_mini.zim/London')
        self.assertEqual(status, 200)
        self.assertIn(b'id="lb-article"', article)
        self.assertNotIn(b'id="lb-front"', article)


if __name__ == '__main__':
    unittest.main()
