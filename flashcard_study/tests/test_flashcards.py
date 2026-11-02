import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from flashcards import (  # noqa: E402
    FlashcardDatabase,
    available_sheets,
    extract_entries,
    load_table,
)


class ExtractTests(unittest.TestCase):
    ROWS = [["Q", "A", "x"], ["a", "b", "c"], ["", "no question", ""], ["q", ""], ["z", "y"]]

    def test_header_skipped(self):
        self.assertEqual(extract_entries(self.ROWS, 0, 1, True), [("a", "b"), ("z", "y")])

    def test_header_kept(self):
        self.assertEqual(extract_entries(self.ROWS, 0, 1, False)[0], ("Q", "A"))

    def test_other_columns(self):
        self.assertEqual(extract_entries(self.ROWS, 2, 0, True), [("c", "a")])

    def test_bad_columns(self):
        with self.assertRaises(ValueError):
            extract_entries(self.ROWS, 0, 0, True)
        with self.assertRaises(ValueError):
            extract_entries(self.ROWS, -1, 1, True)


class LoadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_csv_with_multiline_cell(self):
        f = self.dir / "a.csv"
        f.write_text('Q,A\n"line1\nline2",ans\n', encoding="utf-8")
        self.assertEqual(load_table(f)[1], ["line1\nline2", "ans"])

    def test_semicolon_and_cp1252(self):
        f = self.dir / "b.csv"
        f.write_bytes("Q;A\ncafé;crème\n".encode("cp1252"))
        self.assertEqual(load_table(f)[1], ["café", "crème"])

    def test_tsv(self):
        f = self.dir / "c.tsv"
        f.write_text("Q\tA\nx, y\tz\n", encoding="utf-8")
        self.assertEqual(load_table(f)[1], ["x, y", "z"])

    def test_xlsx_sheets(self):
        from openpyxl import Workbook
        wb = Workbook()
        wb.active.title = "One"
        wb.active.append(["Q", "A"])
        wb.active.append(["a", "b"])
        wb.create_sheet("Two").append(["x", "y"])
        f = self.dir / "d.xlsx"
        wb.save(f)
        self.assertEqual(available_sheets(f), ["One", "Two"])
        self.assertEqual(load_table(f, "Two"), [["x", "y"]])
        with self.assertRaises(ValueError):
            load_table(f, "Missing")

    def test_unsupported_and_missing(self):
        f = self.dir / "e.txt"
        f.write_text("hi")
        with self.assertRaises(ValueError):
            load_table(f)
        with self.assertRaises(ValueError):
            load_table(self.dir / "nope.csv")


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "sub" / "cards.sqlite3"
        self.db = FlashcardDatabase(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_persistence_across_instances(self):
        deck_id, n = self.db.import_cards("Bio", [("a", "b"), ("c", "d")])
        self.assertEqual(n, 2)
        again = FlashcardDatabase(self.path)
        self.assertEqual(again.list_decks()[0].card_count, 2)
        self.assertEqual([c.question for c in again.get_cards(deck_id)], ["a", "c"])

    def test_create_refuses_duplicate_case_insensitive(self):
        self.db.import_cards("Bio", [("a", "b")])
        with self.assertRaises(ValueError):
            self.db.import_cards("bio", [("c", "d")])

    def test_append_and_replace(self):
        deck_id, _ = self.db.import_cards("Bio", [("a", "b")])
        self.db.import_cards("Bio", [("c", "d")], mode="append")
        self.assertEqual([c.position for c in self.db.get_cards(deck_id)], [0, 1])
        self.db.import_cards("Bio", [("e", "f")], mode="replace")
        self.assertEqual([c.question for c in self.db.get_cards(deck_id)], ["e"])

    def test_delete_cascades(self):
        deck_id, _ = self.db.import_cards("Bio", [("a", "b")])
        self.db.delete_deck(deck_id)
        self.assertEqual(self.db.list_decks(), [])
        self.assertEqual(self.db.get_cards(deck_id), [])

    def test_validation(self):
        with self.assertRaises(ValueError):
            self.db.import_cards("  ", [("a", "b")])
        with self.assertRaises(ValueError):
            self.db.import_cards("X", [("", "b"), ("a", "")])
        with self.assertRaises(ValueError):
            self.db.import_cards("X", [("a", "b")], mode="bogus")

    def test_sql_injection_text_is_inert(self):
        evil = "x'); DROP TABLE cards;--"
        deck_id, _ = self.db.import_cards(evil, [(evil, evil)])
        self.assertEqual(self.db.get_cards(deck_id)[0].question, evil)

    @unittest.skipIf(os.name == "nt", "POSIX permissions only")
    def test_db_file_private(self):
        self.assertEqual(self.path.stat().st_mode & 0o077, 0)


if __name__ == "__main__":
    unittest.main()
