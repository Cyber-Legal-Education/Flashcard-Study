# Flashcard Study (Ubuntu desktop app)

A small Python desktop flashcard program. Import a CSV, TSV, or Excel spreadsheet, save its cards in a local SQLite database, and study the deck repeatedly.

## Features

- Desktop interface built with Tkinter (no browser required).
- Import `.csv`, `.tsv`, `.xlsx`, and `.xlsm` files.
- Choose the worksheet and the two columns to use, so the question and answer do not have to be the first two columns.
- Optionally skip a header row.
- Create a deck, append cards to an existing deck, or replace an existing deck during import.
- Store decks and cards persistently in SQLite.
- Show/hide the answer, move to the next or previous card, and restart a session.
- Shuffle cards into a random order without repeating a card until the round is complete.
- Keyboard shortcuts: `Space` shows/hides the answer, `→` moves forward, and `←` moves backward.

## 1. Requirements

- Ubuntu Linux
- Python 3.10 or newer recommended
- Tkinter (`python3-tk` on Ubuntu)
- `openpyxl` and `defusedxml` for Excel files (`.xlsx` / `.xlsm`); both are installed by `requirements.txt`. CSV and TSV imports use Python's standard library only. Excel import refuses to run without `defusedxml`, because it is what protects against malicious XML.

## 2. Set up in VS Codium

Open this folder in VSCodium:

```bash
cd flashcard_study
```

Install the Ubuntu Tkinter package if it is not already installed:

```bash
sudo apt update
sudo apt install python3-tk python3-venv
```

Create and activate a virtual environment:

```bash
python3 -m venv .venv
source .venv/bin/activate
```

Install the Python dependency for Excel support:

```bash
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

Run the desktop app:

```bash
python main.py
```

You can also open `main.py` in VSCodium and use **Run Python File** after selecting the `.venv` interpreter.

## Desktop icon (optional)

After completing the setup above, run this once from the project folder:

```bash
./install_shortcut.sh
```

This adds **Flashcard Study** to your application menu and puts an icon on your Desktop. It launches through `run.sh`, which automatically uses the project's `.venv`. The script prints exactly where it put the icon. On Ubuntu, if the icon shows a warning the first time, right-click it and choose **Allow Launching**. If no Desktop folder is found (or the icon is hidden by your desktop settings), press the Super key and search "Flashcard" to launch from the menu, then right-click it and choose **Add to Favorites** to pin it to the dock.

- Keep the project folder where it is: the shortcut points to it. If you move the folder, run `./install_shortcut.sh` again.
- To remove the shortcuts: `./install_shortcut.sh --remove` (your decks are not deleted).

## 3. Import your spreadsheet

1. Click **Import spreadsheet**.
2. Choose a `.csv`, `.tsv`, `.xlsx`, or `.xlsm` file.
3. Enter a deck name.
4. For Excel workbooks, choose the worksheet.
5. Check **The first row contains column headings** if the first row is a header. Leave it unchecked if the first row is actual flashcard data.
6. Select the question/term column and answer/definition column.
7. Review the preview and click **Import cards**.

Rows with a blank question or blank answer are skipped. The importer does not modify your original spreadsheet.

### Example spreadsheet

The included `sample_flashcards.csv` can be imported as-is. It has two columns named `Question` and `Answer`.

## 4. Where the data is stored

Decks are saved automatically in:

```text
~/.local/share/flashcard_study/flashcards.sqlite3
```

The app creates this directory and database the first time it runs. Your imported decks remain available after closing and reopening the app. Back up this database file to back up your flashcards.

## 5. Run the tests

From the project folder, with the virtual environment activated:

```bash
python -m unittest discover -s tests -v
```

The tests cover spreadsheet row extraction, CSV/TSV/Excel loading, database persistence, appending, replacing, deletion, and input validation.

## Supported file types

- `.csv`: comma-separated or detected common delimiters (comma, semicolon, tab, or pipe)
- `.tsv`: tab-separated
- `.xlsx` / `.xlsm`: Excel workbooks; formulas are read using their last saved cached values

Legacy `.xls` workbooks are not supported. Save those as `.xlsx` or `.csv` first. See *Security and system impact* for size limits.

## Security and system impact

**What the app touches on your computer**

| Where | What | When |
|---|---|---|
| `~/.local/share/flashcard_study/` | The SQLite database (folder `0700`, file `0600`) | Always |
| `~/.local/share/applications/flashcard-study.desktop` and your Desktop | Launcher | Only if you run `install_shortcut.sh` (`--remove` deletes them) |
| Your spreadsheet | Read once, **never modified** | During import |

It never uses the network, never starts other programs, never needs `sudo`, creates no temporary files and leaves nothing running in the background. The installer refuses to run as root. Everything is removed by deleting the project folder, the database folder above, and (if installed) the two launcher files.

**How imported files are treated (they are untrusted input)**

- Only regular files are accepted, read once with a hard size cap, so a folder, device or named pipe cannot hang the app.
- Excel files are zip archives. They are inspected before any parsing, and "zip bombs" (small files that expand to gigabytes) are rejected. Formulas are never evaluated, macros in `.xlsm` files are never run, and links to external workbooks are not followed.
- XML is parsed with `defusedxml` (required) to block entity-expansion attacks.
- A file cannot make the app use unbounded memory by lying about its size: a sheet that claims to be thousands of columns wide is read as at most 50.
- Text is stripped of control characters, and spreadsheet text is only ever *displayed*, never executed or interpreted.
- All database access uses bound parameters (no SQL is ever built from file contents). Deleted decks are overwritten on disk (`secure_delete`).

**Limits** (constants at the top of `flashcards.py`)

| Limit | Value | If exceeded |
|---|---|---|
| File size | 25 MB | Import refused |
| Excel size after unzipping | 150 MB, 1,000 internal files | Import refused |
| Rows per sheet | 100,000 | Import refused |
| Cards per import | 50,000 | Import refused |
| Columns read | first 50 | Later columns are ignored |
| Question / answer length | 4,000 characters | Shortened with "…" |
| Deck name length | 100 characters | Import refused |
| Empty rows in a row | 10,000 | Reading stops there (formatted-but-empty area) |

**Keeping dependencies safe.** The app has only two third-party packages, installed into the project's `.venv` (nothing is installed system-wide). Check them for known vulnerabilities from time to time:

```bash
python -m pip install pip-audit
pip-audit -r requirements.txt
```

**Out of scope.** Another program running as *your* user can already read and change your files, so the app does not try to defend against that.

## Note for VSCodium (snap) users

The snap version of VSCodium redirects some user folders. This project deliberately ignores that: the shortcut is installed under your real `~/.local/share/applications`, and the database is always `~/.local/share/flashcard_study/flashcards.sqlite3`, whether you start the app from the editor, a terminal, or the desktop icon.
