"""A small IMAP and SMTP server for testing espOS's mail app in the simulator (plain TCP on 127.0.0.1; the
simulated board reaches it as 10.0.2.2). It answers the commands lib/imap.lua and lib/smtp.lua use, keeps a log of
them, and keeps what was sent."""
import base64
import re
import socket
import threading

MESSAGES = [
    (1, b"From: =?UTF-8?B?Sm9zw6kgR2FyY8OtYQ==?= <jose@example.com>\r\nTo: me@test.local\r\n"
        b"Subject: =?ISO-8859-1?Q?Caf=E9_tomorrow?=\r\nDate: Thu, 3 Dec 2026 10:00:00 +0100\r\n"
        b"Message-ID: <m1@example.com>\r\nContent-Type: text/plain; charset=iso-8859-1\r\n"
        b"Content-Transfer-Encoding: quoted-printable\r\n\r\nCiao, il caff=E8 =E8 alle 10.\r\nA domani!\r\n"),
    (2, b"From: Ann <ann@example.org>\r\nTo: me@test.local\r\nSubject: Photos\r\nDate: Wed, 2 Dec 2026 09:30:00 +0000\r\n"
        b"Message-ID: <m2@example.org>\r\nContent-Type: multipart/mixed; boundary=B\r\n\r\n--B\r\n"
        b"Content-Type: text/html; charset=utf-8\r\n\r\n<p>Here they are &amp; <b>enjoy</b></p>\r\n--B\r\n"
        b"Content-Type: image/jpeg; name=beach.jpg\r\nContent-Transfer-Encoding: base64\r\n\r\n/9j/4AAQ\r\n--B--\r\n"),
]


class FakeMail:
    def __init__(self, user="me@test.local", password="app pass ë"):
        self.user, self.password = user, password
        self.log, self.sent = [], []
        self.mailbox = [{"uid": uid, "raw": raw, "flags": set()} for uid, raw in MESSAGES]
        self.trash = []
        self.imap = self._listen(self._imap)
        self.smtp = self._listen(self._smtp)
        self.imap_port, self.smtp_port = self.imap.getsockname()[1], self.smtp.getsockname()[1]

    def _listen(self, handler):
        s = socket.socket()
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", 0))
        s.listen(5)

        def loop():
            while True:
                try:
                    c, _ = s.accept()
                except OSError:
                    return
                threading.Thread(target=self._safe, args=(handler, c), daemon=True).start()
        threading.Thread(target=loop, daemon=True).start()
        return s

    def _safe(self, handler, c):
        try:
            handler(c, c.makefile("rwb"))
        except Exception as e:                   # (a broken connection: the test sees it in the log)
            self.log.append(f"error {e!r}")
        finally:
            c.close()

    def uidnext(self):
        return max([m["uid"] for m in self.mailbox + self.trash] + [0]) + 1

    def close(self):
        self.imap.close()
        self.smtp.close()

    # ---------------------------------------------------------------- IMAP
    def _imap(self, c, f):
        def w(s):
            f.write(s if isinstance(s, bytes) else s.encode())
            f.flush()
        w("* OK fake IMAP ready\r\n")
        authed = False
        while True:
            line = f.readline()
            if not line:
                return
            line = line.decode().rstrip("\r\n")
            tag, _, rest = line.partition(" ")
            cmd = rest.split(" ")[0].upper()
            self.log.append("imap " + (rest if cmd not in ("LOGIN", "AUTHENTICATE") else cmd))
            if cmd == "CAPABILITY":
                w("* CAPABILITY IMAP4rev1 AUTH=PLAIN SASL-IR MOVE UIDPLUS\r\n" + f"{tag} OK done\r\n")
            elif cmd == "AUTHENTICATE":
                _, user, pw = base64.b64decode(rest.split(" ")[2]).split(b"\0")
                authed = user.decode() == self.user and pw.decode() == self.password
                w(f"{tag} {'OK logged in' if authed else 'NO [AUTHENTICATIONFAILED] wrong password'}\r\n")
            elif cmd == "LOGIN":
                user, pw = [re.sub(r'\\(.)', r'\1', x) for x in re.findall(r'"((?:[^"\\]|\\.)*)"', rest)]
                authed = user == self.user and pw == self.password
                w(f"{tag} {'OK logged in' if authed else 'NO [AUTHENTICATIONFAILED] wrong password'}\r\n")
            elif not authed:
                w(f"{tag} BAD log in first\r\n")
            elif cmd == "LIST":
                w('* LIST (\\HasNoChildren) "/" "INBOX"\r\n* LIST (\\HasNoChildren \\Trash) "/" "Trash"\r\n'
                  '* LIST (\\HasNoChildren \\Sent) "/" "Sent"\r\n' + f"{tag} OK done\r\n")
            elif cmd == "SELECT":
                w(f"* {len(self.mailbox)} EXISTS\r\n* OK [UIDNEXT {self.uidnext()}] next\r\n{tag} OK [READ-WRITE] selected\r\n")
            elif cmd == "STATUS":
                unseen = sum(1 for m in self.mailbox if "\\Seen" not in m["flags"])
                w(f"* STATUS INBOX (UNSEEN {unseen} UIDNEXT {self.uidnext()})\r\n{tag} OK done\r\n")
            elif cmd == "FETCH":
                a, b = rest.split(" ")[1].split(":")
                for seq in range(int(a), int(b) + 1):
                    m = self.mailbox[seq - 1]
                    head = m["raw"].split(b"\r\n\r\n")[0] + b"\r\n\r\n"
                    flags = " ".join(sorted(m["flags"]))
                    w(f"* {seq} FETCH (UID {m['uid']} FLAGS ({flags}) RFC822.SIZE {len(m['raw'])} BODY[HEADER.FIELDS (FROM)] "
                      f"{{{len(head)}}}\r\n".encode() + head + b")\r\n")
                w(f"{tag} OK fetched\r\n")
            elif cmd == "UID":
                sub, uid = rest.split(" ")[1].upper(), int(rest.split(" ")[2])
                m = next((x for x in self.mailbox if x["uid"] == uid), None)
                if sub == "FETCH" and m:
                    w(f"* 1 FETCH (UID {uid} BODY[]<0> {{{len(m['raw'])}}}\r\n".encode() + m["raw"] + b")\r\n")
                elif sub == "STORE" and m:
                    (m["flags"].discard if "-FLAGS" in rest else m["flags"].add)("\\Seen" if "Seen" in rest else "\\Deleted")
                elif sub == "MOVE" and m:
                    self.mailbox.remove(m)
                    self.trash.append(m)
                w(f"{tag} OK done\r\n")
            elif cmd == "APPEND":
                n = int(rest.rsplit("{", 1)[1].rstrip("}"))
                w("+ go on\r\n")
                self.sent_copy = f.read(n)
                f.readline()
                w(f"{tag} OK appended\r\n")
            elif cmd == "LOGOUT":
                w(f"* BYE\r\n{tag} OK bye\r\n")
                return
            else:
                w(f"{tag} OK\r\n")

    # ---------------------------------------------------------------- SMTP
    def _smtp(self, c, f):
        def w(s):
            f.write(s.encode())
            f.flush()
        w("220 fake SMTP\r\n")
        mail = {"to": []}
        while True:
            line = f.readline()
            if not line:
                return
            line = line.decode().rstrip("\r\n")
            up = line.upper()
            self.log.append("smtp " + (line if not up.startswith("AUTH") else "AUTH"))
            if up.startswith("EHLO"):
                w("250-fake.local\r\n250-8BITMIME\r\n250 AUTH PLAIN LOGIN\r\n")
            elif up.startswith("AUTH PLAIN"):
                _, user, pw = base64.b64decode(line.split(" ")[2]).split(b"\0")
                ok = user.decode() == self.user and pw.decode() == self.password
                w("235 ok\r\n" if ok else "535 wrong password\r\n")
            elif up.startswith("MAIL FROM:"):
                mail["from"] = line[10:].strip("<> ")
                w("250 ok\r\n")
            elif up.startswith("RCPT TO:"):
                mail["to"].append(line[8:].strip("<> "))
                w("250 ok\r\n")
            elif up == "DATA":
                w("354 go on\r\n")
                lines = []
                while True:
                    d = f.readline().decode("utf-8", "replace")
                    if d.rstrip("\r\n") == ".":
                        break
                    lines.append(d[1:] if d.startswith("..") else d)
                mail["data"] = "".join(lines)
                self.sent.append(mail)
                mail = {"to": []}
                w("250 queued\r\n")
            elif up == "QUIT":
                w("221 bye\r\n")
                return
            else:
                w("250 ok\r\n")
