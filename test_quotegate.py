"""Tests for the checker, memory cards and pipeline. No model calls."""
import tempfile
import unittest
from pathlib import Path

import quotegate as q

SOURCE = """#define BOOT_DELAY_MS 1500

void startMotor(int speed) {
  if (speed > MAX_SPEED) speed = MAX_SPEED;
  motorWrite(speed);
}
"""


def claim(text, quote, file="motor.cpp"):
    return {"claim": text, "quotes": [{"file": file, "quote": quote}]}


class Gate(unittest.TestCase):
    excerpts = [{"file": "motor.cpp", "start": 1, "text": SOURCE}]

    def test_real_quote_passes_and_gets_its_line(self):
        c = claim("startMotor caps speed at MAX_SPEED.",
                  "void startMotor(int speed) {\nif (speed > MAX_SPEED) speed = MAX_SPEED;")
        self.assertEqual(q.check(c, self.excerpts), (True, ""))
        self.assertEqual(c["quotes"][0]["line"], 3)

    def test_invented_quote_fails(self):
        self.assertFalse(q.check(claim("Speed is capped.", "speed = min(speed, 255);"), self.excerpts)[0])

    def test_wrong_file_fails(self):
        c = claim("Delay.", "#define BOOT_DELAY_MS 1500", file="other.cpp")
        self.assertFalse(q.check(c, self.excerpts)[0])

    def test_tiny_quote_fails(self):
        self.assertFalse(q.check(claim("A block ends.", "}"), self.excerpts)[0])

    def test_no_quote_fails(self):
        self.assertFalse(q.check({"claim": "Trust me.", "quotes": []}, self.excerpts)[0])

    def test_wrong_number_fails_only_when_strict(self):
        c = claim("The boot delay is 500 ms.", "#define BOOT_DELAY_MS 1500")
        self.assertFalse(q.check(c, self.excerpts, strict=True)[0])
        self.assertTrue(q.check(c, self.excerpts, strict=False)[0])

    def test_name_of_surrounding_function_is_allowed(self):
        c = claim("startMotor passes speed to motorWrite.", "motorWrite(speed);")
        self.assertEqual(q.check(c, self.excerpts), (True, ""))

    def test_identifier_not_in_quote_fails(self):
        c = claim("stopMotor uses the boot delay.", "#define BOOT_DELAY_MS 1500")
        self.assertFalse(q.check(c, self.excerpts)[0])


class Parsing(unittest.TestCase):
    def test_blocks_and_need(self):
        reply = ("CLAIM: The delay is 1500.\nFILE: motor.cpp\nQUOTE:\n<<<\n"
                 "#define BOOT_DELAY_MS 1500\n>>>\nNEED: where the delay is used\n")
        claims, needs = q.parse_answer(reply)
        self.assertEqual(needs, ["where the delay is used"])
        self.assertEqual(claims[0]["claim"], "The delay is 1500.")
        self.assertEqual(claims[0]["quotes"][0]["quote"], "#define BOOT_DELAY_MS 1500")


class MemoryAndPipeline(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        (self.root / "motor.cpp").write_text(SOURCE, encoding="utf-8")
        (self.root / ".env").write_text("TOKEN=abc", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def fake(self, *answers):
        replies = list(answers)

        def llm(model, system, prompt):
            self.assertNotIn("TOKEN=abc", prompt)
            text = "PICK: 1" if model == q.SELECTOR_MODEL else replies.pop(0)
            return text, {"calls": 1}
        return llm

    def test_only_verified_claims_are_shown_and_saved(self):
        good = "CLAIM: The delay is 1500.\nFILE: motor.cpp\nQUOTE:\n<<<\n#define BOOT_DELAY_MS 1500\n>>>\n"
        bad = "CLAIM: It beeps.\nFILE: motor.cpp\nQUOTE:\n<<<\nbeep(3, LOUD);\n>>>\n"
        result = q.answer(self.root, "boot delay?", llm=self.fake(good + bad))
        self.assertEqual([c["claim"] for c in result["claims"]], ["The delay is 1500."])
        self.assertEqual(len(result["rejected"]), 1)
        self.assertEqual(len(result["rounds"]), 1)  # something passed: no second round
        self.assertEqual(len(q.load_cards(self.root)[0]), 1)

    def test_second_round_only_when_nothing_passed(self):
        result = q.answer(self.root, "beeper?", llm=self.fake("NEED: a beeper", "NEED: a beeper"))
        self.assertEqual(len(result["rounds"]), 2)
        self.assertEqual(result["needs"], ["a beeper"])

    def test_card_is_dropped_when_its_file_changes(self):
        c = claim("The delay is 1500.", "#define BOOT_DELAY_MS 1500")
        c["quotes"][0]["line"] = 1
        q.save_card(self.root, c)
        self.assertEqual(len(q.load_cards(self.root)[0]), 1)
        (self.root / "motor.cpp").write_text(SOURCE.replace("1500", "900"), encoding="utf-8")
        cards, dropped = q.load_cards(self.root)
        self.assertEqual((cards, dropped), ([], 1))


class SecretNames(unittest.TestCase):
    def test_code_about_passwords_is_read(self):
        for name in ("password_validation.py", "password_reset_form.html", "SecretSanta.java",
                     "credential_store.go", "password.service.ts", "secretsManager.js"):
            self.assertFalse(q.is_secret(name), name)

    def test_files_that_hold_secrets_are_not_read(self):
        for name in ("secrets.py", "credentials.py", "Passwords.java", "_secrets.py", "local_secrets.py",
                     "client-secrets.js", "secrets.prod.ts", "secret_key.rb", "credentials.json",
                     "client_secret_123.json", "passwords.txt", "db_password.yaml", "set_password.sh",
                     "users_passwords.sql", ".env", ".env.local", ".env.py", "server.key", "cert.pem"):
            self.assertTrue(q.is_secret(name), name)


class BigFiles(unittest.TestCase):
    def test_files_up_to_the_limit_are_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name, size in (("big.py", 200_000), ("generated.json", q.MAX_FILE_BYTES + 1)):
                (Path(tmp) / name).write_text("x" * size, encoding="utf-8")
            self.assertEqual([rel for rel, _ in q.project_files(Path(tmp))], ["big.py"])

    def test_a_long_file_is_lined_up_around_its_changes(self):
        old = [line for i in range(3000) for line in (f"def f{i}():", "    {", "    }", "")]
        new = list(old)
        for at in (9000, 5000, 1000):  # from the end, so the earlier places stay put
            new[at:at + 1] = ["added", "    }"]
        rebuilt, taken = [], 0
        for tag, i1, i2, j1, j2 in q.line_changes(old, new):
            rebuilt += old[i1:i2] if tag == "equal" else new[j1:j2]
            taken += 0 if tag == "equal" else i2 - i1
        self.assertEqual(rebuilt, new)
        self.assertLess(taken, 10)


if __name__ == "__main__":
    unittest.main()
