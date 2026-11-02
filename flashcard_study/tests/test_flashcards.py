import io
import os
import re
import signal
import sqlite3
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import flashcards  # noqa: E402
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


def _make_xlsx(path, rows):
    from openpyxl import Workbook
    wb = Workbook()
    for row in rows:
        wb.active.append(row)
    wb.save(path)


class _TempDirCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()


class UntrustedFileTests(_TempDirCase):
    """Imported files are untrusted: limits must hold whatever a file claims."""

    def test_spoofed_sheet_dimension_does_not_inflate_rows(self):
        base = self.dir / "base.xlsx"
        _make_xlsx(base, [["Q", "A"], ["x", "y"], ["z", "w"]])
        spoofed = self.dir / "spoof.xlsx"
        with zipfile.ZipFile(base) as zin, zipfile.ZipFile(spoofed, "w", zipfile.ZIP_DEFLATED) as zout:
            for name in zin.namelist():
                data = zin.read(name)
                if name == "xl/worksheets/sheet1.xml":
                    data = re.sub(rb'<dimension ref="[^"]*"/>', b'<dimension ref="A1:XFD1048576"/>', data)
                zout.writestr(name, data)
        rows = load_table(spoofed)
        self.assertEqual(len(rows), 3)
        self.assertLessEqual(max(len(r) for r in rows), flashcards.MAX_COLUMNS)
        self.assertEqual(max(len(r) for r in rows), 2)  # padding is trimmed away

    def test_excel_rows_are_read_with_a_column_cap(self):
        """The cap must reach openpyxl, otherwise a spoofed width costs seconds per few thousand rows."""
        from openpyxl.worksheet._read_only import ReadOnlyWorksheet
        path = self.dir / "w.xlsx"
        _make_xlsx(path, [["Q", "A"], ["a", "b"]])
        original, seen = ReadOnlyWorksheet.iter_rows, {}

        def spy(sheet, *args, **kwargs):
            seen.update(kwargs)
            return original(sheet, *args, **kwargs)

        with mock.patch.object(ReadOnlyWorksheet, "iter_rows", spy):
            load_table(path)
        self.assertEqual(seen.get("max_col"), flashcards.MAX_COLUMNS)

    def _xlsx_with_big_member(self, size):
        path = self.dir / "bomb.xlsx"
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("[Content_Types].xml", "<Types/>")
            z.writestr("xl/sharedStrings.xml", b"a" * size)   # compresses to a few KB
        return path

    def test_zip_bomb_is_rejected_before_parsing(self):
        path = self._xlsx_with_big_member(5 * 1024 * 1024)
        self.assertLess(path.stat().st_size, 100_000)          # tiny on disk...
        with mock.patch.object(flashcards, "MAX_UNCOMPRESSED_BYTES", 1024 * 1024):
            with self.assertRaisesRegex(ValueError, "expands to more than"):
                load_table(path)
            with self.assertRaisesRegex(ValueError, "expands to more than"):
                available_sheets(path)

    def test_too_many_zip_members_rejected(self):
        path = self.dir / "many.xlsx"
        with zipfile.ZipFile(path, "w") as z:
            for i in range(10):
                z.writestr(f"f{i}.xml", "x")
        with mock.patch.object(flashcards, "MAX_ZIP_MEMBERS", 5):
            with self.assertRaisesRegex(ValueError, "too many internal files"):
                load_table(path)

    def test_non_zip_with_excel_extension_gives_friendly_error(self):
        path = self.dir / "fake.xlsx"
        path.write_text("this is not a workbook")
        with self.assertRaisesRegex(ValueError, "not a valid Excel workbook"):
            load_table(path)

    def test_excel_refused_when_defusedxml_missing(self):
        path = self.dir / "w.xlsx"
        _make_xlsx(path, [["Q", "A"], ["a", "b"]])
        import openpyxl
        with mock.patch.object(openpyxl, "DEFUSEDXML", False):
            with self.assertRaisesRegex(RuntimeError, "defusedxml"):
                load_table(path)
            with self.assertRaisesRegex(RuntimeError, "defusedxml"):
                available_sheets(path)

    def test_oversized_file_rejected(self):
        path = self.dir / "big.csv"
        path.write_text("Q,A\n" + "a,b\n" * 100)
        with mock.patch.object(flashcards, "MAX_FILE_BYTES", 100):
            with self.assertRaisesRegex(ValueError, "larger than"):
                load_table(path)

    def test_directory_is_rejected(self):
        folder = self.dir / "folder.csv"
        folder.mkdir()
        with self.assertRaises(ValueError):
            load_table(folder)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "needs POSIX FIFOs")
    def test_fifo_cannot_hang_the_app(self):
        fifo = self.dir / "pipe.csv"
        os.mkfifo(fifo)

        def on_timeout(*_):
            raise AssertionError("reading a FIFO blocked")

        old = signal.signal(signal.SIGALRM, on_timeout)
        signal.alarm(5)
        try:
            with self.assertRaises(ValueError):
                load_table(fifo)
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, old)

    def test_row_limit(self):
        path = self.dir / "rows.csv"
        path.write_text("Q,A\n" + "a,b\n" * 20)
        with mock.patch.object(flashcards, "MAX_ROWS", 10):
            with self.assertRaisesRegex(ValueError, "more than 10 rows"):
                load_table(path)

    def test_trailing_blank_area_is_ignored_not_an_error(self):
        path = self.dir / "blanks.csv"
        path.write_text("Q,A\na,b\n" + ",\n" * 50)
        with mock.patch.object(flashcards, "MAX_BLANK_ROW_RUN", 5), mock.patch.object(flashcards, "MAX_ROWS", 10):
            self.assertEqual(load_table(path), [["Q", "A"], ["a", "b"]])

    def test_extra_columns_are_capped(self):
        path = self.dir / "wide.csv"
        path.write_text(",".join(f"c{i}" for i in range(200)) + "\n")
        self.assertEqual(len(load_table(path)[0]), flashcards.MAX_COLUMNS)

    def test_unsupported_type_rejected(self):
        with self.assertRaisesRegex(ValueError, "Unsupported"):
            available_sheets(self.dir / "notes.txt")


class TextHygieneTests(_TempDirCase):
    def setUp(self):
        super().setUp()
        self.db = FlashcardDatabase(self.dir / "cards.sqlite3")

    def test_control_characters_removed_and_text_shortened(self):
        deck_id, _ = self.db.import_cards(
            "Deck", [("who\x00 am\x07 I?", "a" * (flashcards.MAX_FIELD_CHARS + 500)), ("multi\r\nline", "ok")]
        )
        first, second = self.db.get_cards(deck_id)
        self.assertEqual(first.question, "who am I?")
        self.assertEqual(len(first.answer), flashcards.MAX_FIELD_CHARS)
        self.assertTrue(first.answer.endswith("…"))
        self.assertEqual(second.question, "multi\nline")

    def test_load_strips_control_characters_from_cells(self):
        path = self.dir / "c.csv"
        path.write_bytes(b"Q,A\nhi\x01there,yes\n")
        self.assertEqual(load_table(path)[1], ["hithere", "yes"])

    def test_deck_name_is_normalised_and_limited(self):
        deck_id, _ = self.db.import_cards("  My \n\t deck  ", [("a", "b")])
        self.assertEqual(self.db.list_decks()[0].name, "My deck")
        self.assertIsNotNone(self.db.find_deck("my   DECK"))          # same normalisation for lookups
        with self.assertRaisesRegex(ValueError, "limited to"):
            self.db.import_cards("x" * (flashcards.MAX_DECK_NAME_CHARS + 1), [("a", "b")])

    def test_card_count_limit(self):
        with mock.patch.object(flashcards, "MAX_CARDS_PER_IMPORT", 3):
            with self.assertRaisesRegex(ValueError, "Too many cards"):
                self.db.import_cards("Big", [(f"q{i}", f"a{i}") for i in range(10)])
        self.assertEqual(self.db.list_decks(), [])                    # nothing half-imported


class PrivacyTests(_TempDirCase):
    @unittest.skipIf(os.name == "nt", "POSIX permissions only")
    def test_default_location_ignores_xdg_and_is_private(self):
        home = self.dir / "home"
        other = self.dir / "elsewhere"
        home.mkdir()
        with mock.patch.dict(os.environ, {"HOME": str(home), "XDG_DATA_HOME": str(other)}):
            db = FlashcardDatabase()
        expected = home / ".local" / "share" / "flashcard_study"
        self.assertEqual(db.path.parent, expected)
        self.assertFalse(other.exists())
        self.assertEqual(expected.stat().st_mode & 0o777, 0o700)
        self.assertEqual(db.path.stat().st_mode & 0o777, 0o600)

    @unittest.skipIf(os.name == "nt", "POSIX permissions only")
    def test_loose_permissions_from_older_versions_are_tightened(self):
        path = self.dir / "old.sqlite3"
        FlashcardDatabase(path)
        os.chmod(path, 0o644)
        FlashcardDatabase(path)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_deleted_cards_are_overwritten_on_disk(self):
        path = self.dir / "s.sqlite3"
        db = FlashcardDatabase(path)
        marker = "UNIQUE-SECRET-MARKER-12345"
        deck_id, _ = db.import_cards("Private", [(marker, marker)])
        self.assertIn(marker.encode(), path.read_bytes())
        db.delete_deck(deck_id)
        self.assertNotIn(marker.encode(), path.read_bytes())

    def test_corrupt_database_raises_a_catchable_error(self):
        path = self.dir / "bad.sqlite3"
        path.write_bytes(b"this is definitely not a sqlite database" * 100)
        with self.assertRaises(sqlite3.DatabaseError):
            FlashcardDatabase(path)


if __name__ == "__main__":
    unittest.main()
