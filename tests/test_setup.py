"""From an empty folder to cards on the screen, against a pretend Gmail."""
import datetime as dt, imaplib, json, os, sys, tempfile, unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fake
import autostart, mail, pdfs, server, settings


class Setup(unittest.TestCase):
    def setUp(self):
        self.d, self.g = tempfile.TemporaryDirectory(), fake.Gmail()
        for p in (mock.patch("settings.DATA", self.d.name), mock.patch("mail.server", self.g.connect)):
            p.start()
            self.addCleanup(p.stop)
        self.app = server.App()
        self.post = lambda path, **b: self.app.post(path, b)
        self.cards = lambda: {c["last4"]: c for c in self.app.get("/api/state")["cards"]}

    def tearDown(self):
        self.app.store.db.close()
        self.g.shutdown()
        self.g.server_close()
        self.d.cleanup()

    def files(self):
        return b"".join(open(os.path.join(p, f), "rb").read() for p, _, fs in os.walk(self.d.name) for f in fs)

    def test_the_whole_way(self):
        for user, password in (("someone", fake.PASSWORD), (fake.USER, "my normal password"), (fake.USER, "zzzzzzzzzzzzzzzz")):
            with self.assertRaises((ValueError, mail.MailError)):
                self.post("/api/setup/gmail", user=user, password=password)
        self.assertEqual(settings.read(), {})                                   # nothing kept until Gmail says yes
        self.post("/api/setup/gmail", user=fake.USER, password="abcd abcd abcd abcd")
        self.assertEqual(self.app.sync(), dict(added=3, alerts=3))
        st = self.app.status()
        self.assertEqual((st["connected"], st["locked"], st["name"]), ("imap", 3, ""))
        self.assertEqual({k: (len(c["bills"]), len(c["since"])) for k, c in self.cards().items()}, {"1111": (0, 1), "2222": (0, 1), "4444": (0, 1)})
        for bad in (dict(name="Asha Example", born="4 July"), dict(name="", born="1990-07-04")):
            with self.assertRaises(ValueError):
                self.post("/api/setup/pdf", **bad)
        self.post("/api/setup/pdf", name="Ms. Asha Example", born="1990-07-04")
        self.app.sync()
        self.assertEqual((self.app.status()["locked"], self.app.status()["name"]), (1, "Asha"))
        c = self.cards()
        self.assertEqual({k: (x["label"], x["statement"] and x["statement"]["left"], x["gap"], len(x["since"])) for k, x in c.items()},
                         {"1111": ("HDFC Millennia", 70000, 0, 1), "2222": ("HDFC Regalia Gold", 90000, 0, 1), "4444": ("ICICI Bank", None, None, 1)})
        self.post("/api/setup/pdf", password="something else")
        self.app.sync()
        self.assertEqual((self.app.status()["locked"], self.cards()["3333"]["statement"]["left"]), (0, 40000))
        self.assertEqual(sorted(settings.read()["pdf_passwords"]), ["ASHA0407", "ASHA2222", "something else"])
        self.assertNotIn(b"1990-07-04", self.files())
        self.assertNotIn(b"THIEF", self.files())                                # forged mail leaves no trace
        self.assertEqual(self.app.sync(), dict(added=0, alerts=0))              # every mail is handled once
        self.assertTrue(all("newer_than:3d" in q or "newer_than:35d" in q for q in self.g.queries[-2:]), self.g.queries[-2:])

    def test_another_gmail_is_read_from_the_start(self):
        self.post("/api/setup/gmail", user=fake.USER, password=fake.PASSWORD)
        self.app.sync()
        self.app.sync()
        self.assertIn("newer_than:35d", self.g.queries[-1])
        with mock.patch("fake.USER", "other@gmail.com"):
            self.post("/api/setup/gmail", user=fake.USER, password=fake.PASSWORD)
            self.app.sync()
        self.assertTrue("newer_than:60d" in self.g.queries[-2] and "newer_than:400d" in self.g.queries[-1], self.g.queries[-2:])

    def test_only_reads_and_files_are_private(self):
        self.post("/api/setup/gmail", user=fake.USER, password=fake.PASSWORD)
        self.app.sync()
        self.assertEqual(set(self.g.seen), {"CAPABILITY", "LOGIN", "LIST", "EXAMINE", "UID SEARCH", "UID FETCH", "LOGOUT"})
        self.assertIn("Alle Nachrichten", self.g.box)                           # All Mail, whatever the language
        for f in os.listdir(self.d.name):
            self.assertEqual(os.stat(os.path.join(self.d.name, f)).st_mode & 0o077, 0, f)
        out = json.dumps(self.app.get("/api/state"))
        self.assertNotIn(fake.PASSWORD, out)
        self.assertNotIn(fake.USER, out)
        self.post("/api/setup/forget")
        self.assertNotIn(fake.PASSWORD.encode(), self.files())

    def test_trouble_is_told(self):
        self.post("/api/setup/gmail", user=fake.USER, password=fake.PASSWORD)
        with mock.patch("mail.server", side_effect=OSError), self.assertRaises(mail.MailError):
            self.app.sync()
        self.assertIn("internet", self.app.status()["problem"])
        with mock.patch("sync.fetch", side_effect=KeyError("Rs 500 at SECRET SHOP")), self.assertRaises(mail.MailError):
            self.app.sync()
        self.assertNotIn("SECRET", self.app.status()["problem"])
        self.app.sync()
        self.assertIsNone(self.app.status()["problem"])

    def test_google_sign_in(self):
        with self.assertRaises(ValueError):
            self.post("/api/setup/google", client="{}")
        client = json.dumps(dict(installed=dict(client_id="id", client_secret="sec")))
        url = self.post("/api/setup/google", client=client)["url"]
        self.assertIn("gmail.readonly", url)
        self.assertIn("127.0.0.1%3A4840%2Foauth", url)
        with self.assertRaises(mail.MailError):
            self.app.came_back("code=x&state=wrong")
        with mock.patch("mail.http", return_value=dict(refresh_token="r")):
            self.app.came_back("code=x&state=" + self.app.signin.state)
        self.assertEqual((self.app.status()["connected"], settings.read()["mail"]["refresh"]), ("google", "r"))
        with self.assertRaises(mail.MailError):
            self.app.came_back("code=x&state=again")


class Small(unittest.TestCase):
    def test_asks_for_old_and_new_bank_addresses(self):
        import sync
        for old, new in (("axisbank.com", "axis.bank.in"), ("icicibank.com", "icici.bank.in"), ("hdfcbank.net", "hdfcbank.bank.in"), ("idfcfirstbank.com", "idfcfirst.bank.in")):
            self.assertIn("@" + old, sync.STATEMENTS)
            self.assertIn("@" + new, sync.STATEMENTS)

    def test_only_signed_bank_mail(self):
        f = lambda v: mail.sender([("From", "x"), ("Authentication-Results", v), ("Authentication-Results", "mx.google.com; dkim=pass header.i=@axis.bank.in")])
        self.assertEqual(f("mx.google.com; dkim=pass header.i=@icici.bank.in header.s=a"), "icici")
        self.assertEqual(f("mx.google.com; dkim=pass header.i=@mail.hdfcbank.net"), "hdfc")
        for bad in ("mx.google.com; dkim=fail header.i=@icici.bank.in", "mx.google.com; dkim=pass header.i=@noticici.bank.in.evil.com", "evil.com; dkim=pass header.i=@icici.bank.in", ""):
            self.assertIsNone(f(bad))

    def test_card_names(self):
        for issuer, subject, want in (("hdfc", "Your HDFC Bank - Swiggy HDFC Bank Credit Card Statement - May", "HDFC Swiggy"), ("hdfc", "Your HDFC Bank - Tata Neu Infinity HDFC Bank Credit Card Statement - May", "HDFC Tata Neu Infinity"),
                                      ("icici", "ICICI Bank Credit Card Statement for the period", None), ("icici", "Amazon Pay ICICI Bank Credit Card Statement", "Amazon Pay ICICI"), ("idfc", "Your IDFC FIRST Millennia Credit Card Statement", "IDFC FIRST Millennia"), ("axis", "Your Credit Card Statement", None)):
            self.assertEqual(pdfs.product(issuer, subject), want)
        self.assertFalse(pdfs.is_statement("idfc", "Your IDFC FIRST Bank account statement"))
        self.assertFalse(pdfs.is_statement(None, "Credit Card Statement"))

    def test_passwords(self):
        c = pdfs.candidates("Mr. A B Example", dt.date(1990, 7, 4), ["1111"])
        for want in ("abex0407", "ABEX0407", "0407", "04071990", "ABEX1111"):
            self.assertIn(want, c)
        with tempfile.TemporaryDirectory() as d:
            for key in ("ABEX0407", ""):
                with open(d + "/a.pdf", "wb") as f:
                    f.write(fake.pdf("x", key))
                self.assertEqual(pdfs.opens(d + "/a.pdf", c), key)
            with open(d + "/a.pdf", "wb") as f:
                f.write(fake.pdf("x", "other"))
            self.assertIsNone(pdfs.opens(d + "/a.pdf", c))

    def test_autostart_files(self):
        import plistlib
        with tempfile.TemporaryDirectory() as d, mock.patch("settings.DATA", d + "/a & b"):
            p = plistlib.loads(autostart.plist(["--tailscale", "--evil"]).encode())
        self.assertEqual((p["ProgramArguments"][-1], "--no-browser" in p["ProgramArguments"], p["Label"]), ("--tailscale", True, "app.carddocket"))
        self.assertIn('server.py" "--no-browser"\n', autostart.unit([]))


if __name__ == "__main__":
    unittest.main()
