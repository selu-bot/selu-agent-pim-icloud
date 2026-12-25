"""What a mail says reaches the reader: its words, where its links lead,
and - when it has no words - what it consists of instead.

The mails here are written the way shops, booking systems and newsletter
services write them: no plain-text part or one that only points at a
browser, a long head of styles, nested layout tables, quoted-printable or
base64, another charset than UTF-8.  Every sender, address and number is
made up.
"""

import base64
import json
import logging
import quopri
import unittest
from email.header import Header

import capability_pb2

import mailtext
from tests import CONFIG, point_at, samples, server
from tests.fake_imap import FakeImapServer, Mailbox

TRACKED = (
    "https://click.moveat-mail.example/lnk/AAAA1234/BBBB5678?u=42&t=order&"
    "sig=0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
)
VIEW_ONLINE = (
    "https://mail.parkresort.example/pub/sf/ResponseForm?_ri_=X0Gzc2X%3DAQpglLjHJlTQG&_ei_=Ek2m"
    "-T4Lk9ib0iPtm&_di_=e2ep8bg0123456789"
)

# A head as a newsletter builder writes it: longer than the mail's words.
HEAD = (
    '<!doctype html>\r\n<html lang="und" dir="auto" xmlns="http://www.w3.org/1999/xhtml" '
    'xmlns:v="urn:schemas-microsoft-com:vml" xmlns:o="urn:schemas-microsoft-com:office:office">\r\n'
    "<head>\r\n<title></title>\r\n<!--[if !mso]><!-->\r\n"
    '<meta http-equiv="X-UA-Compatible" content="IE=edge">\r\n<!--<![endif]-->\r\n'
    '<meta http-equiv="Content-Type" content="text/html; charset=UTF-8">\r\n'
    '<style type="text/css">\r\n#outlook a { padding:0; }\r\n'
    "body { margin:0;padding:0;-webkit-text-size-adjust:100%; }\r\n"
    + "".join(
        f".mj-column-per-{width} {{ width:{width}% !important; max-width: {width}%; }}\r\n"
        for width in range(1, 101)
    )
    + "</style>\r\n<!--[if mso]>\r\n<noscript><xml><o:OfficeDocumentSettings><o:AllowPNG/>"
    "<o:PixelsPerInch>96</o:PixelsPerInch></o:OfficeDocumentSettings></xml></noscript>\r\n<![endif]-->\r\n"
    '<link href="https://fonts.example/css?family=Ubuntu" rel="stylesheet" type="text/css">\r\n'
    "</head>\r\n"
)

ORDER_HTML = (
    HEAD
    + '<body style="word-spacing:normal;background-color:#ffffff;">\r\n'
    '<div style="display:none;font-size:1px;color:#ffffff;line-height:1px;max-height:0px;">'
    "Deine Tickets sind da&#847;&zwnj;&nbsp;&#847;&zwnj;&nbsp;</div>\r\n"
    '<div aria-roledescription="email" role="article" lang="und" dir="auto">\r\n'
    '<!--[if mso | IE]><table align="center" border="0" cellpadding="0"><tr><td><![endif]-->\r\n'
    '<table align="center" border="0" role="presentation" style="width:100%;"><tbody><tr><td>\r\n'
    '<a href="https://moveat.example/"><img src="https://cdn.moveat.example/logo.png" alt="Moveat" width="120"></a>\r\n'
    '<table role="presentation"><tbody>\r\n'
    "<tr><td><h1>Food-Walk M&uuml;nster</h1></td></tr>\r\n"
    "<tr><td>13 Feb., 2027</td><td>&nbsp;</td><td>4 Tickets</td></tr>\r\n"
    "<tr><td><p>Vielen Dank f&uuml;r deine Bestellung! Deine Tickets findest du in der App.</p></td></tr>\r\n"
    "<tr><td>#1</td><td>Startzeit</td><td>12:30 (Vegan)</td></tr>\r\n"
    "<tr><td>#2</td><td>Startzeit</td><td>12:30</td></tr>\r\n"
    "<tr><td>Gesamtbetrag</td><td>196,00&nbsp;&euro;</td></tr>\r\n"
    f'<tr><td><a href="{TRACKED.replace("&", "&amp;")}" style="background:#000;color:#fff" target="_blank">'
    "<table><tr><td>App &ouml;ffnen oder herunterladen</td></tr></table></a></td></tr>\r\n"
    '<tr><td><p>Fragen? <a href="mailto:hallo@moveat.example">Schreib uns</a>.</p>'
    '<p><a href="#top">Nach oben</a> <a href="javascript:void(0)">Drucken</a></p></td></tr>\r\n'
    "</tbody></table>\r\n</td></tr></tbody></table>\r\n"
    "<!--[if mso | IE]></td></tr></table><![endif]-->\r\n</div>\r\n"
    '<img src="https://click.moveat-mail.example/open/AAAA1234.gif" width="1" height="1" alt="">\r\n'
    "</body>\r\n</html>\r\n"
)

BOOKING_HTML = (
    HEAD
    + "<body><table><tr><td><h2>Ihre Buchung Nr. 40001234</h2>"
    "<p>Anreise: Montag, 5. April 2027. Abreise: Mittwoch, 7. April 2027. 2 Erwachsene, 1 Kind.</p>"
    "<p>Gesamtpreis: 612,00 EUR. Die Restzahlung ist bis zum 5. M&auml;rz 2027 f&auml;llig.</p>"
    '<p><a href="https://booking.parkresort.example/doc/40001234.pdf">Buchungsbest&auml;tigung als PDF</a></p>'
    "</td></tr></table></body></html>"
)
STAND_IN_TEXT = (
    "Hallo,\r\n\r\nWenn Sie den Inhalt dieser Email nicht lesen können, klicken Sie bitte hier :\r\n"
    f" {VIEW_ONLINE}\r\n"
)

PNG = samples.blank_png()


def headers(subject: str, content_type: str, extra: tuple = ()) -> list[str]:
    return [
        "From: Moveat <hallo@moveat.example>", "To: me@icloud.example",
        "Subject: " + Header(subject, "utf-8").encode(),
        "Date: Fri, 25 Dec 2026 08:16:40 +0100", "Message-ID: <order-1@moveat.example>",
        "MIME-Version: 1.0", f"Content-Type: {content_type}", *extra,
    ]


def quoted(text: str, charset: str = "utf-8") -> str:
    """Text as quoted-printable, with the soft line breaks that cut long
    lines - addresses included - after 76 characters."""
    return quopri.encodestring(text.encode(charset)).decode("ascii").replace("\n", "\r\n")


def based(data: bytes) -> str:
    encoded = base64.b64encode(data).decode("ascii")
    return "\r\n".join(encoded[at:at + 76] for at in range(0, len(encoded), 76))


def single(subject: str, content_type: str, encoding: str, body: str) -> bytes:
    lines = headers(subject, content_type, (f"Content-Transfer-Encoding: {encoding}",))
    return ("\r\n".join(lines) + "\r\n\r\n" + body + "\r\n").encode("ascii")


def multipart(subject: str, kind: str, parts: list[str], boundary: str = "b1") -> bytes:
    lines = headers(subject, f'multipart/{kind}; boundary="{boundary}"')
    return ("\r\n".join(lines) + "\r\n\r\n" + nested(parts, boundary)).encode("ascii")


def nested(parts: list[str], boundary: str) -> str:
    return "".join(f"--{boundary}\r\n{part}\r\n" for part in parts) + f"--{boundary}--\r\n"


def part(content_type: str, encoding: str, body: str, *extra: str) -> str:
    lines = [f"Content-Type: {content_type}", f"Content-Transfer-Encoding: {encoding}", *extra]
    return "\r\n".join(lines) + "\r\n\r\n" + body


def html_part(html: str, charset: str = "utf-8") -> str:
    return part(f'text/html; charset="{charset}"', "quoted-printable", quoted(html, charset))


def text_part(text: str) -> str:
    return part('text/plain; charset="utf-8"', "quoted-printable", quoted(text))


ORDER = single("Bestellbestätigung", 'text/html; charset="utf-8"', "quoted-printable", quoted(ORDER_HTML))


class MailTest(unittest.TestCase):
    def setUp(self):
        self.mailbox = Mailbox()
        self.fake = FakeImapServer(self.mailbox)
        self.addCleanup(self.fake.close)
        point_at(self.fake)
        server._PREVIEW_FETCH["works"] = True
        self.addCleanup(server._PREVIEW_FETCH.__setitem__, "works", True)

    def deliver(self, raw: bytes) -> str:
        return f"INBOX:77:{self.mailbox.add_raw(raw)}"

    def invoke(self, tool, **args):
        return server.PimCapabilityServicer().Invoke(
            capability_pb2.InvokeRequest(
                tool_name=tool,
                capability_id="pim",
                args_json=json.dumps(args).encode(),
                config_json=json.dumps(CONFIG).encode(),
            ),
            None,
        )

    def result(self, tool, **args):
        response = self.invoke(tool, **args)
        self.assertEqual(response.error, "")
        return json.loads(response.result_json)

    def read(self, raw: bytes, **args) -> dict:
        return self.result("get_email", email_id=self.deliver(raw), **args)


class HtmlOnly(MailTest):
    """An order confirmation without a plain-text part: the mail that came
    back as 2000 characters of styles."""

    def test_the_fixture_is_what_made_the_mail_unreadable(self):
        # Its first 2000 characters hold no word of the mail.
        self.assertNotIn("Food-Walk", ORDER_HTML[:2000])
        self.assertIn("=\r\n", ORDER.decode("ascii"))  # soft line breaks

    def test_its_words_are_the_text(self):
        mail = self.read(ORDER)
        text = mail["body_text"]
        self.assertEqual(mail["body_format"], "html")
        for said in (
            "Food-Walk Münster", "13 Feb., 2027 | 4 Tickets", "Vielen Dank für deine Bestellung!",
            "#1 | Startzeit | 12:30 (Vegan)", "Gesamtbetrag | 196,00 €",
        ):
            self.assertIn(said, text)

    def test_styles_comments_and_the_hidden_preview_line_are_not(self):
        mail = self.read(ORDER)
        for noise in ("mj-column", "padding", "<", "mso", "OfficeDocumentSettings", "Deine Tickets sind da", "͏", "‌"):
            self.assertNotIn(noise, mail["body_text"])
        self.assertNotIn("body_html", mail)
        self.assertNotIn("note", mail)

    def test_a_link_keeps_where_it_leads(self):
        mail = self.read(ORDER)
        self.assertIn("App öffnen oder herunterladen [2]", mail["body_text"])
        self.assertEqual(mail["links"], [
            {"n": 1, "text": "Moveat", "url": "https://moveat.example/"},
            # Whole, in one piece, `&amp;` read as `&`.
            {"n": 2, "text": "App öffnen oder herunterladen", "url": TRACKED},
            {"n": 3, "text": "Schreib uns", "url": "mailto:hallo@moveat.example"},
        ])
        # A link to a place in the mail or to a script leads nowhere.
        self.assertIn("Nach oben", mail["body_text"])
        self.assertIn("instructions", mail["caution"])

    def test_base64_in_another_charset(self):
        raw = single(
            "Ihre Rechnung", 'text/html; charset="iso-8859-1"', "base64",
            based("<html><body><p>Rechnungsbetrag: 48,90 € fällig am 3. März</p></body></html>".encode("cp1252")),
        ).replace(b"iso-8859-1", b"windows-1252")
        self.assertEqual(self.read(raw)["body_text"], "Rechnungsbetrag: 48,90 € fällig am 3. März")

    def test_broken_html_still_gives_its_words(self):
        raw = single("Hinweis", "text/html", "7bit", "<table><tr><td><p>Der Termin ist am 4. Mai<td><b>um 10 Uhr")
        self.assertEqual(self.read(raw)["body_text"], "Der Termin ist am 4. Mai | um 10 Uhr")


class Hidden(unittest.TestCase):
    """What a mail hides is left out, and never more than that."""

    def text(self, html: str) -> str:
        return mailtext.html_to_text(html)["text"]

    def test_a_hidden_cell_that_is_never_closed_ends_with_its_row(self):
        html = (
            "<table><tr><td style='display:none'>Vorschau<td>Ihre Bestellung 4711 ist unterwegs und kommt am Dienstag."
            "<tr><td>Lieferung an: Musterweg 1</table><p>Viele Grüße</p>"
        )
        self.assertEqual(
            self.text(html),
            "Ihre Bestellung 4711 ist unterwegs und kommt am Dienstag.\nLieferung an: Musterweg 1\n\nViele Grüße",
        )

    def test_a_table_inside_a_hidden_cell_is_hidden_with_it(self):
        html = (
            "<table><tr><td style='display:none'><table><tr><td>versteckt</td></tr></table></td>"
            "<td>Sichtbar: der Termin ist am 3. Mai um 10 Uhr in der Praxis.</td></tr></table>"
        )
        self.assertEqual(self.text(html), "Sichtbar: der Termin ist am 3. Mai um 10 Uhr in der Praxis.")

    def test_nested_hidden_elements_of_the_same_name(self):
        html = (
            "<div style='display: none'><div>a</div><div><div>b</div></div></div>"
            "<div>Der Rest der Nachricht bleibt lesbar, auch nach dem Versteckten.</div>"
        )
        self.assertEqual(self.text(html), "Der Rest der Nachricht bleibt lesbar, auch nach dem Versteckten.")

    def test_a_hidden_paragraph_and_list_item_without_an_end(self):
        html = (
            "<p style='display:none'>weg<p>Erster Absatz mit genug Worten, damit er für sich steht."
            "<ul><li hidden>weg<li>Punkt eins<li>Punkt zwei</ul>"
        )
        self.assertEqual(
            self.text(html), "Erster Absatz mit genug Worten, damit er für sich steht.\n\n- Punkt eins\n- Punkt zwei"
        )

    def test_a_mail_that_hides_all_it_says_is_read_anyway(self):
        html = "<div style='display:none'><p>Ihr Code lautet 482913. Er gilt zehn Minuten.</p>"
        self.assertEqual(self.text(html), "Ihr Code lautet 482913. Er gilt zehn Minuten.")

    def test_sizes_that_only_begin_with_a_zero_hide_nothing(self):
        html = "<p style='font-size:0.9em;opacity:0.8;max-height:0.5em'>Kleingedrucktes</p>"
        self.assertEqual(self.text(html), "Kleingedrucktes")


class TextAndHtml(MailTest):
    def test_a_stand_in_text_part_gives_way_to_the_html_part(self):
        """"If you cannot read this email, click here": the page behind that
        link shows the same sentence; the booking is in the HTML part."""
        mail = self.read(multipart("Ihre Buchung", "alternative", [text_part(STAND_IN_TEXT), html_part(BOOKING_HTML)]))
        self.assertEqual(mail["body_format"], "html")
        self.assertIn("Anreise: Montag, 5. April 2027", mail["body_text"])
        self.assertIn("bis zum 5. März 2027 fällig", mail["body_text"])
        self.assertNotIn("nicht lesen können", mail["body_text"])
        self.assertEqual(mail["links"], [{
            "n": 1, "text": "Buchungsbestätigung als PDF",
            "url": "https://booking.parkresort.example/doc/40001234.pdf",
        }])

    def test_a_text_part_that_says_what_the_mail_says_is_the_text(self):
        text = (
            "Hallo Jan,\r\n\r\nder Elternabend ist am 14. Januar um 18 Uhr in der Aula.\r\n"
            "Bitte gib bis Freitag Bescheid, ob du kommst.\r\n\r\nViele Grüße\r\nAnna\r\n"
        )
        html = (
            "<html><body><p>Hallo Jan,</p><p>der Elternabend ist am 14. Januar um 18 Uhr in der Aula.<br>"
            'Bitte gib bis Freitag Bescheid, ob du kommst: <a href="https://schule.example/abend?id=7&amp;k=2">'
            "zur Anmeldung</a></p><p>Viele Gr&uuml;&szlig;e<br>Anna</p></body></html>"
        )
        mail = self.read(multipart("Elternabend", "alternative", [text_part(text), html_part(html)]))
        self.assertEqual(mail["body_format"], "text")
        self.assertTrue(mail["body_text"].startswith("Hallo Jan,\n\nder Elternabend"))
        # The text part left the link out; the list has it.
        self.assertEqual(mail["links"], [
            {"n": 1, "text": "zur Anmeldung", "url": "https://schule.example/abend?id=7&k=2"},
        ])

    def test_a_long_address_in_a_text_part_stays_in_one_piece(self):
        mail = self.read(single("Link", 'text/plain; charset="utf-8"', "quoted-printable", quoted(STAND_IN_TEXT)))
        self.assertIn(VIEW_ONLINE, mail["body_text"])
        self.assertEqual(mail["body_format"], "text")
        self.assertEqual(mail["links"], [])

    def test_text_inside_nested_parts_with_a_picture_and_a_file(self):
        related = (
            'Content-Type: multipart/related; boundary="b3"\r\n\r\n'
            + nested([
                html_part(
                    "<html><body><p>Anbei die Rechnung f&uuml;r Dezember.</p>"
                    '<img src="cid:logo@roofer.example" alt="Roofer Dach"></body></html>'
                ),
                part("image/png", "base64", based(PNG), "Content-ID: <logo@roofer.example>",
                     'Content-Disposition: inline; filename="logo.png"'),
            ], "b3")
        )
        alternative = (
            'Content-Type: multipart/alternative; boundary="b2"\r\n\r\n'
            + nested([text_part("\r\n"), related], "b2")
        )
        pdf = part("application/pdf", "base64", based(samples.text_pdf([["Rechnung 2026-12"]])),
                   'Content-Disposition: attachment; filename="Rechnung.pdf"')
        mail = self.read(multipart("Rechnung Dezember", "mixed", [alternative, pdf]))
        self.assertEqual(mail["body_format"], "html")
        self.assertIn("Anbei die Rechnung für Dezember.", mail["body_text"])
        self.assertEqual(
            [(entry["filename"], entry["inline"]) for entry in mail["attachments"]],
            [("logo.png", True), ("Rechnung.pdf", False)],
        )

    def test_a_signed_mail_is_read(self):
        signature = part("application/pkcs7-signature; name=smime.p7s", "base64", based(b"\x30\x80" * 40),
                         'Content-Disposition: attachment; filename="smime.p7s"')
        raw = multipart("Vertrag", 'signed; protocol="application/pkcs7-signature"; micalg=sha-256',
                        [text_part("Der Vertrag ist unterschrieben und liegt bei.\r\n"), signature])
        mail = self.read(raw)
        self.assertEqual(mail["body_text"], "Der Vertrag ist unterschrieben und liegt bei.")


class NoText(MailTest):
    """A mail without words is not empty: the result says what it is."""

    def test_only_a_file(self):
        pdf = part("application/pdf", "base64", based(samples.text_pdf([["Rechnung 2026-12"]])),
                   'Content-Disposition: attachment; filename="Rechnung.pdf"')
        mail = self.read(multipart("Rechnung", "mixed", [pdf]))
        self.assertEqual(mail["body_text"], "")
        self.assertEqual(mail["body_format"], "none")
        self.assertIn("This email has no text of its own.", mail["note"])
        self.assertIn("It came with 1 file: Rechnung.pdf (attachment_id 1).", mail["note"])
        self.assertIn("get_attachment", mail["note"])
        self.assertIn("do not call it empty", mail["note"])

    def test_only_pictures(self):
        html = (
            '<html><body><a href="https://shop.example/angebot?k=1"><img src="cid:a@shop.example"></a>'
            '<img src="https://cdn.shop.example/banner.jpg"></body></html>'
        )
        picture = part("image/png", "base64", based(PNG), "Content-ID: <a@shop.example>",
                       'Content-Disposition: inline; filename="angebot.png"')
        mail = self.read(multipart("Nur heute", "related", [html_part(html), picture]))
        self.assertEqual(mail["body_text"], "[picture] [1]")
        note = mail["note"]
        self.assertIn("This email has no text of its own.", note)
        self.assertIn("It shows 1 picture sent with it (attachment_id 1)", note)
        self.assertIn("It shows 1 picture that the sender's server delivers only when the email is opened", note)
        self.assertIn("Where its links lead is listed in links.", note)
        self.assertEqual(mail["links"], [{"n": 1, "text": "picture", "url": "https://shop.example/angebot?k=1"}])

    def test_a_calendar_invitation(self):
        invite = part('text/calendar; method=REQUEST; charset="utf-8"', "7bit",
                      "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nSUMMARY:Elternabend\r\n"
                      "DTSTART:20270114T170000Z\r\nEND:VEVENT\r\nEND:VCALENDAR")
        mail = self.read(multipart("Einladung: Elternabend", "mixed", [text_part("\r\n"), invite]))
        self.assertIn("It is a calendar invitation and came with 1 file: invite.ics (attachment_id 1).", mail["note"])

    def test_an_encrypted_mail(self):
        raw = multipart(
            "Vertraulich", 'encrypted; protocol="application/pgp-encrypted"',
            [part("application/pgp-encrypted", "7bit", "Version: 1"),
             part("application/octet-stream; name=encrypted.asc", "7bit",
                  "-----BEGIN PGP MESSAGE-----\r\n\r\nhQEMA0madeup\r\n-----END PGP MESSAGE-----")],
        )
        mail = self.read(raw)
        self.assertEqual(mail["body_text"], "")
        self.assertIn("encrypted", mail["note"])
        self.assertIn("their own mail program", mail["note"])

    def test_nothing_but_a_subject(self):
        mail = self.read(single("Ruf mich bitte an", 'text/plain; charset="utf-8"', "7bit", ""))
        self.assertEqual(mail["body_text"], "")
        self.assertIn("the subject line is all it says", mail["note"])
        self.assertNotIn("caution", mail)

    def test_a_few_words_and_a_picture(self):
        html = '<html><body><p>Schau mal!</p><img src="https://cdn.shop.example/flyer.jpg"></body></html>'
        mail = self.read(single("Flyer", 'text/html; charset="utf-8"', "quoted-printable", quoted(html)))
        self.assertEqual(mail["body_text"], "Schau mal!")
        self.assertIn("hardly any text", mail["note"])


class LongMails(MailTest):
    def test_a_long_text_comes_in_pages(self):
        rows = "".join(f"<tr><td>Position {n}</td><td>{n},00 EUR</td></tr>" for n in range(1, 2001))
        raw = single("Aufstellung", 'text/html; charset="utf-8"', "quoted-printable",
                     quoted(f"<html><body><table>{rows}</table></body></html>"))
        email_id = self.deliver(raw)
        first = self.result("get_email", email_id=email_id)
        self.assertLessEqual(len(first["body_text"]), 20_000)
        self.assertTrue(first["body_text"].startswith("Position 1 | 1,00 EUR"))
        self.assertEqual((first["page"], first["next_page"]), (1, 2))
        self.assertIn(f"This is page 1 of {first['page_count']} of the email's text. Pass page=2", first["note"])
        last = self.result("get_email", email_id=email_id, page=first["page_count"])
        self.assertTrue(last["body_text"].endswith("Position 2000 | 2000,00 EUR"))
        self.assertIsNone(last["next_page"])
        self.assertEqual(
            self.invoke("get_email", email_id=email_id, page=first["page_count"] + 1).error,
            f"invalid_arguments: There is no page {first['page_count'] + 1}: "
            f"the text of this email has {first['page_count']} page(s).",
        )
        self.assertEqual(
            self.invoke("get_email", email_id=email_id, page="zwei").error,
            "invalid_arguments: page must be a whole number, 1 or higher.",
        )

    def test_a_newsletter_with_hundreds_of_links(self):
        links = "".join(f'<p><a href="https://news.example/a/{n}?utm=x&amp;n={n}">Artikel {n}</a></p>' for n in range(1, 201))
        again = '<p><a href="https://news.example/a/1?utm=x&amp;n=1">Noch einmal Artikel 1</a></p>'
        mail = self.read(single("Newsletter", 'text/html; charset="utf-8"', "quoted-printable",
                                quoted(f"<html><body>{links}{again}</body></html>")))
        self.assertEqual(len(mail["links"]), mailtext.MAX_LINKS)
        self.assertIn("Artikel 60 [60]", mail["body_text"])
        self.assertIn("Artikel 61\n", mail["body_text"])
        self.assertIn("Noch einmal Artikel 1 [1]", mail["body_text"])
        self.assertIn("The email has 140 more links than the 60 listed.", mail["note"])


class Previews(MailTest):
    """A list of mails shows how each one begins."""

    def test_the_lists_show_the_first_words_of_an_html_mail(self):
        self.deliver(ORDER)
        for tool in ("check_email", "search_emails"):
            with self.subTest(tool=tool):
                (item,) = self.result(tool)["emails"]
                self.assertTrue(
                    item["snippet"].startswith("Moveat Food-Walk Münster 13 Feb., 2027 | 4 Tickets Vielen Dank"),
                    item["snippet"],
                )
                self.assertLessEqual(len(item["snippet"]), 200)
                self.assertNotIn("[", item["snippet"])
                self.assertEqual(item["subject"], "Bestellbestätigung")

    def test_a_plain_mail(self):
        self.mailbox.add("Dach", body="Hallo Jan,\r\ndas Angebot für das Dach kommt morgen.")
        (item,) = self.result("check_email")["emails"]
        self.assertEqual(item["snippet"], "Hallo Jan, das Angebot für das Dach kommt morgen.")
        self.assertFalse(item["is_read"])

    def test_a_list_fetches_the_beginning_of_a_mail_and_leaves_it_unread(self):
        big = samples.attach(samples.mail(body="Im Anhang die Fotos vom Dach."), b"\xff" * 600_000, "fotos.bin")
        self.deliver(samples.wire(big))
        (item,) = self.result("check_email")["emails"]
        self.assertEqual(item["snippet"], "Im Anhang die Fotos vom Dach.")
        asked = [items for items in self.fake.fetches if "BODY" in items or "RFC822" in items]
        self.assertEqual(asked, [f"(UID INTERNALDATE FLAGS BODY.PEEK[]<0.{server.PREVIEW_BYTES}>)"])

    def test_a_server_that_does_not_hand_out_beginnings_still_lists_the_mails(self):
        self.fake.refuse_partial = True
        self.deliver(ORDER)
        self.deliver(ORDER.replace(b"order-1@", b"order-2@"))
        logging.disable(logging.NOTSET)
        self.addCleanup(logging.disable, logging.CRITICAL)
        with self.assertLogs("pim", level="WARNING"):
            items = self.result("check_email")["emails"]
        self.assertEqual([item["subject"] for item in items], ["Bestellbestätigung"] * 2)
        self.assertEqual([item["snippet"] for item in items], ["", ""])
        # Asked once, then headers only.
        self.assertEqual(sum("BODY.PEEK" in items for items in self.fake.fetches), 1)

    def test_a_mail_cut_in_the_middle_of_a_part_is_still_listed(self):
        self.deliver(single("Lang", 'text/html; charset="utf-8"', "base64",
                            based(("<html><body><p>Der Anfang zählt.</p>" + "<p>mehr</p>" * 20_000).encode())))
        (item,) = self.result("check_email")["emails"]
        self.assertEqual(item["subject"], "Lang")
        self.assertTrue(item["snippet"].startswith("Der Anfang zählt. mehr"), item["snippet"])


class Addresses(unittest.TestCase):
    def test_what_is_a_link_and_what_is_not(self):
        for raw, cleaned in (
            ("https://a.example/x?a=1&b=2", "https://a.example/x?a=1&b=2"),
            ("  https://a.example/x \n", "https://a.example/x"),
            ("https://a.example/lang/\r\n    weiter?x=1", "https://a.example/lang/weiter?x=1"),
            ("//cdn.example/seite", "https://cdn.example/seite"),
            ("https://a.example/mit leerzeichen", "https://a.example/mit%20leerzeichen"),
            ("mailto:anna@roofer.example", "mailto:anna@roofer.example"),
            ("tel:+4925711234", "tel:+4925711234"),
            ("#top", ""), ("cid:logo@x.example", ""), ("javascript:alert(1)", ""),
            ("data:text/html;base64,AAAA", ""), ("file:///etc/passwd", ""), ("", ""), (None, ""),
            ("https://", ""), ("https://a.example/" + "x" * 5000, ""),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(mailtext.clean_url(raw), cleaned)

    def test_entities_in_an_address_are_read(self):
        seen = mailtext.html_to_text('<a href="https://a.example/x?a=1&amp;b=2&#38;c=3">weiter</a>')
        self.assertEqual(seen["links"][0]["url"], "https://a.example/x?a=1&b=2&c=3")


if __name__ == "__main__":
    unittest.main()
