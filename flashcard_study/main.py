"""Flashcard Study - a simple desktop flashcard application for Ubuntu."""

from __future__ import annotations

import os
import random
import sqlite3
import sys
import tkinter as tk
import traceback
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Optional

from flashcards import (
    MAX_DECK_NAME_CHARS,
    Deck,
    Flashcard,
    FlashcardDatabase,
    available_sheets,
    default_database_path,
    extract_entries,
    load_table,
)

PREVIEW_CHARS = 200  # keep the import preview small however long a cell is


class ImportWizard(tk.Toplevel):
    """Small import wizard for selecting a deck, sheet, and two columns."""

    def __init__(self, parent: "FlashcardApp", file_path: Path) -> None:
        super().__init__(parent)
        self.app = parent
        self.file_path = file_path
        self.title("Import spreadsheet")
        self.transient(parent)
        self.resizable(True, False)
        self.minsize(570, 390)

        try:
            self.sheet_names = available_sheets(file_path)
            self.sheet_var = tk.StringVar(value=self.sheet_names[0])
            self.rows = load_table(file_path, self.sheet_var.get())
        except Exception as exc:  # Display file or dependency errors in the GUI.
            messagebox.showerror("Could not open spreadsheet", str(exc), parent=parent)
            self.destroy()
            return

        default_name = " ".join(file_path.stem.replace("_", " ").split())[:MAX_DECK_NAME_CHARS]
        self.deck_name_var = tk.StringVar(value=default_name)
        self.header_var = tk.BooleanVar(value=True)
        self.question_var = tk.StringVar()
        self.answer_var = tk.StringVar()
        self.column_map: dict[str, int] = {}

        self._build_ui()
        self._refresh_columns()
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self.update_idletasks()
        self._center_over_parent()
        # Make the dialog modal. grab_set() fails on some window managers if the
        # window is not visible yet, so wait for it and tolerate failure.
        try:
            self.wait_visibility()
            self.grab_set()
        except tk.TclError:
            pass

    def _build_ui(self) -> None:
        outer = ttk.Frame(self, padding=18)
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(1, weight=1)

        ttk.Label(outer, text="Source file", font=("TkDefaultFont", 9, "bold")).grid(
            row=0, column=0, sticky="w", pady=(0, 4)
        )
        ttk.Label(outer, text=self.file_path.name).grid(
            row=0, column=1, sticky="w", pady=(0, 12)
        )

        ttk.Label(outer, text="Deck name").grid(row=1, column=0, sticky="w", pady=5)
        ttk.Entry(outer, textvariable=self.deck_name_var).grid(
            row=1, column=1, sticky="ew", pady=5
        )

        if len(self.sheet_names) > 1 or self.file_path.suffix.lower() in {".xlsx", ".xlsm"}:
            ttk.Label(outer, text="Worksheet").grid(row=2, column=0, sticky="w", pady=5)
            sheet_box = ttk.Combobox(
                outer, textvariable=self.sheet_var, values=self.sheet_names, state="readonly"
            )
            sheet_box.grid(row=2, column=1, sticky="ew", pady=5)
            sheet_box.bind("<<ComboboxSelected>>", self._on_sheet_changed)

        self.header_check = ttk.Checkbutton(
            outer,
            text="The first row contains column headings (skip it)",
            variable=self.header_var,
            command=self._refresh_columns,
        )
        self.header_check.grid(row=3, column=0, columnspan=2, sticky="w", pady=(12, 8))

        ttk.Label(outer, text="Question / term column").grid(row=4, column=0, sticky="w", pady=5)
        self.question_box = ttk.Combobox(
            outer, textvariable=self.question_var, state="readonly"
        )
        self.question_box.grid(row=4, column=1, sticky="ew", pady=5)
        self.question_box.bind("<<ComboboxSelected>>", lambda _event: self._update_preview())

        ttk.Label(outer, text="Answer / definition column").grid(row=5, column=0, sticky="w", pady=5)
        self.answer_box = ttk.Combobox(outer, textvariable=self.answer_var, state="readonly")
        self.answer_box.grid(row=5, column=1, sticky="ew", pady=5)
        self.answer_box.bind("<<ComboboxSelected>>", lambda _event: self._update_preview())

        ttk.Separator(outer).grid(row=6, column=0, columnspan=2, sticky="ew", pady=12)
        ttk.Label(outer, text="Preview", font=("TkDefaultFont", 9, "bold")).grid(
            row=7, column=0, columnspan=2, sticky="w"
        )
        self.preview_label = ttk.Label(
            outer, text="Choose the columns that contain your questions and answers.",
            wraplength=520, justify="left"
        )
        self.preview_label.grid(row=8, column=0, columnspan=2, sticky="w", pady=(5, 12))

        buttons = ttk.Frame(outer)
        buttons.grid(row=9, column=0, columnspan=2, sticky="e")
        ttk.Button(buttons, text="Cancel", command=self.destroy).pack(side="right", padx=(8, 0))
        ttk.Button(buttons, text="Import cards", command=self._import).pack(side="right")

    def _center_over_parent(self) -> None:
        self.update_idletasks()
        x = self.app.winfo_rootx() + max(0, (self.app.winfo_width() - self.winfo_width()) // 2)
        y = self.app.winfo_rooty() + max(0, (self.app.winfo_height() - self.winfo_height()) // 2)
        self.geometry(f"+{x}+{y}")

    def _on_sheet_changed(self, _event: object = None) -> None:
        try:
            self.rows = load_table(self.file_path, self.sheet_var.get())
            self._refresh_columns()
        except Exception as exc:
            messagebox.showerror("Could not read worksheet", str(exc), parent=self)

    def _clear_columns(self, message: str) -> None:
        self.column_map.clear()
        self.question_var.set("")
        self.answer_var.set("")
        self.question_box["values"] = []
        self.answer_box["values"] = []
        self.preview_label.configure(text=message)

    def _refresh_columns(self) -> None:
        if not self.rows:
            self._clear_columns("The selected worksheet is empty.")
            return

        column_count = max((len(row) for row in self.rows), default=0)
        if column_count < 2:
            self._clear_columns("At least two columns are required.")
            return

        header = self.rows[0] if self.header_var.get() else []
        labels: list[str] = []
        self.column_map.clear()
        for index in range(column_count):
            heading = header[index].strip() if index < len(header) else ""
            label = f"Column {index + 1}" + (f" — {heading}" if heading else "")
            labels.append(label)
            self.column_map[label] = index

        self.question_box["values"] = labels
        self.answer_box["values"] = labels
        old_question = self.question_var.get()
        old_answer = self.answer_var.get()
        self.question_var.set(old_question if old_question in labels else labels[0])
        self.answer_var.set(old_answer if old_answer in labels else labels[1])
        self._update_preview()

    @staticmethod
    def _shorten(text: str) -> str:
        text = " ".join(text.split())
        return text if len(text) <= PREVIEW_CHARS else text[: PREVIEW_CHARS - 1] + "…"

    def _update_preview(self) -> None:
        if not self.rows:
            return
        question_label = self.question_var.get()
        answer_label = self.answer_var.get()
        if question_label not in self.column_map or answer_label not in self.column_map:
            return
        q_col = self.column_map[question_label]
        a_col = self.column_map[answer_label]
        start = 1 if self.header_var.get() else 0
        sample = next(
            (
                (row[q_col] if q_col < len(row) else "", row[a_col] if a_col < len(row) else "")
                for row in self.rows[start:]
                if (q_col < len(row) and row[q_col].strip())
                or (a_col < len(row) and row[a_col].strip())
            ),
            None,
        )
        if sample:
            self.preview_label.configure(
                text=f"Question: {self._shorten(sample[0]) or '(blank)'}\nAnswer: {self._shorten(sample[1]) or '(blank)'}"
            )
        else:
            self.preview_label.configure(text="No data rows were found under the selected headings.")

    def _import(self) -> None:
        deck_name = self.deck_name_var.get().strip()
        if not deck_name:
            messagebox.showwarning("Deck name required", "Enter a name for this deck.", parent=self)
            return
        if self.question_var.get() not in self.column_map or self.answer_var.get() not in self.column_map:
            messagebox.showwarning("Select columns", "Choose a question column and an answer column.", parent=self)
            return

        q_col = self.column_map[self.question_var.get()]
        a_col = self.column_map[self.answer_var.get()]
        try:
            entries = extract_entries(self.rows, q_col, a_col, self.header_var.get())
        except ValueError as exc:
            messagebox.showerror("Invalid columns", str(exc), parent=self)
            return
        if not entries:
            messagebox.showwarning(
                "No flashcards found",
                "No rows contained both a question and an answer. Check the selected columns and header setting.",
                parent=self,
            )
            return

        existing = self.app.database.find_deck(deck_name)
        mode = "create"
        if existing:
            choice = messagebox.askyesnocancel(
                "Deck already exists",
                f'"{existing.name}" already contains {existing.card_count} cards.\n\n'
                "Yes: append the imported cards\nNo: replace all cards in this deck\nCancel: do nothing",
                parent=self,
            )
            if choice is None:
                return
            mode = "append" if choice else "replace"

        try:
            deck_id, imported_count = self.app.database.import_cards(deck_name, entries, mode)
        except Exception as exc:
            messagebox.showerror("Import failed", str(exc), parent=self)
            return

        self.destroy()
        self.app.refresh_decks(select_id=deck_id)
        action = {"create": "created", "append": "added to", "replace": "replaced in"}[mode]
        messagebox.showinfo(
            "Import complete",
            f"Imported {imported_count} flashcards. The cards were {action} the deck '{deck_name}'.",
            parent=self.app,
        )


class FlashcardApp(tk.Tk):
    def __init__(self, database: Optional[FlashcardDatabase] = None) -> None:
        super().__init__()
        self.title("Flashcard Study")
        self.geometry("900x680")
        self.minsize(650, 520)

        self.database = database or FlashcardDatabase()
        self.decks: list[Deck] = []
        self.cards: list[Flashcard] = []
        self.order: list[int] = []
        self.position = 0
        self.round_number = 1
        self.answer_visible = False
        self.shuffle_var = tk.BooleanVar(value=True)
        self.deck_var = tk.StringVar()
        self.deck_id_by_label: dict[str, int] = {}

        self._configure_style()
        self._build_ui()
        self.refresh_decks()
        self.bind("<space>", self._space_shortcut)
        self.bind("<Right>", self._arrow_shortcut(self.next_card))
        self.bind("<Left>", self._arrow_shortcut(self.previous_card))
        self.focus_set()

    def report_callback_exception(self, exc_type, exc_value, exc_tb) -> None:
        """Show errors from button/key handlers in a dialog.

        Tk normally prints them to stderr, which is invisible when the app is
        started from a desktop icon.
        """
        traceback.print_exception(exc_type, exc_value, exc_tb, file=sys.stderr)
        try:
            messagebox.showerror(
                "Unexpected error",
                f"Something went wrong:\n\n{exc_type.__name__}: {exc_value}\n\nYour saved decks are not affected.",
                parent=self,
            )
        except tk.TclError:
            pass

    def _focused_widget(self) -> Optional[tk.Misc]:
        # focus_get() can raise KeyError (e.g. while a combobox list is open).
        try:
            return self.focus_get()
        except (KeyError, tk.TclError):
            return None

    def _configure_style(self) -> None:
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("Title.TLabel", font=("TkDefaultFont", 20, "bold"))
        style.configure("Question.TLabel", font=("TkDefaultFont", 23, "bold"))
        style.configure("Answer.TLabel", font=("TkDefaultFont", 15))
        style.configure("Muted.TLabel", foreground="#666666")
        style.configure("Primary.TButton", padding=(16, 9))

    def _build_ui(self) -> None:
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)

        header = ttk.Frame(self, padding=(22, 18, 22, 10))
        header.grid(row=0, column=0, sticky="ew")
        header.columnconfigure(0, weight=1)
        ttk.Label(header, text="Flashcard Study", style="Title.TLabel").grid(
            row=0, column=0, sticky="w"
        )
        ttk.Button(header, text="Import spreadsheet", command=self.choose_import_file).grid(
            row=0, column=1, padx=(8, 0)
        )
        ttk.Button(header, text="Delete deck", command=self.delete_selected_deck).grid(
            row=0, column=2, padx=(8, 0)
        )

        main = ttk.Frame(self, padding=(22, 8, 22, 20))
        main.grid(row=1, column=0, sticky="nsew")
        main.columnconfigure(0, weight=1)
        main.rowconfigure(2, weight=1)

        deck_bar = ttk.Frame(main)
        deck_bar.grid(row=0, column=0, sticky="ew", pady=(0, 15))
        deck_bar.columnconfigure(1, weight=1)
        ttk.Label(deck_bar, text="Study deck:").grid(row=0, column=0, padx=(0, 9))
        self.deck_box = ttk.Combobox(deck_bar, textvariable=self.deck_var, state="readonly")
        self.deck_box.grid(row=0, column=1, sticky="ew")
        self.deck_box.bind("<<ComboboxSelected>>", self._on_deck_selected)
        self.deck_count_label = ttk.Label(deck_bar, text="No decks yet", style="Muted.TLabel")
        self.deck_count_label.grid(row=0, column=2, padx=(12, 0))

        session_bar = ttk.Frame(main)
        session_bar.grid(row=1, column=0, sticky="ew", pady=(0, 10))
        ttk.Checkbutton(
            session_bar,
            text="Shuffle cards (random order)",
            variable=self.shuffle_var,
            command=self.restart_session,
        ).pack(side="left")
        ttk.Button(session_bar, text="Restart session", command=self.restart_session).pack(side="right")

        card_area = ttk.Frame(main, padding=20, relief="ridge")
        card_area.grid(row=2, column=0, sticky="nsew")
        card_area.columnconfigure(0, weight=1)
        card_area.rowconfigure(1, weight=1)
        card_area.rowconfigure(3, weight=1)

        ttk.Label(card_area, text="QUESTION / TERM", style="Muted.TLabel").grid(
            row=0, column=0, pady=(8, 0)
        )
        self.question_label = ttk.Label(
            card_area,
            text="Import a spreadsheet to create your first deck.",
            style="Question.TLabel",
            justify="center",
            anchor="center",
            wraplength=760,
        )
        self.question_label.grid(row=1, column=0, sticky="nsew", padx=20, pady=18)
        self.answer_frame = ttk.Frame(card_area, padding=(20, 12))
        self.answer_frame.grid(row=2, column=0, sticky="ew")
        self.answer_caption = ttk.Label(self.answer_frame, text="ANSWER / DEFINITION", style="Muted.TLabel")
        self.answer_caption.pack(pady=(0, 7))
        self.answer_label = ttk.Label(
            self.answer_frame,
            text="",
            style="Answer.TLabel",
            justify="center",
            anchor="center",
            wraplength=760,
        )
        self.answer_label.pack(fill="x")
        self.answer_frame.grid_remove()

        card_area.bind("<Configure>", self._on_card_resize)

        self.progress_label = ttk.Label(main, text="", style="Muted.TLabel", anchor="center")
        self.progress_label.grid(row=3, column=0, sticky="ew", pady=(12, 8))

        controls = ttk.Frame(main)
        controls.grid(row=4, column=0, sticky="ew")
        controls.columnconfigure(0, weight=1)
        controls.columnconfigure(1, weight=1)
        controls.columnconfigure(2, weight=1)
        self.previous_button = ttk.Button(controls, text="← Previous", command=self.previous_card)
        self.previous_button.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        self.show_button = ttk.Button(
            controls, text="Show answer", style="Primary.TButton", command=self.toggle_answer
        )
        self.show_button.grid(row=0, column=1, sticky="ew", padx=6)
        self.next_button = ttk.Button(
            controls, text="Next card →", style="Primary.TButton", command=self.next_card
        )
        self.next_button.grid(row=0, column=2, sticky="ew", padx=(6, 0))

        footer = ttk.Label(
            main,
            text="Tip: press Space to show/hide the answer, or use ← and → to navigate.",
            style="Muted.TLabel",
            anchor="center",
        )
        footer.grid(row=5, column=0, sticky="ew", pady=(14, 0))

    def _on_card_resize(self, event: tk.Event) -> None:
        wrap = max(200, event.width - 80)
        if wrap != getattr(self, "_wrap", None):
            self._wrap = wrap
            self.question_label.configure(wraplength=wrap)
            self.answer_label.configure(wraplength=wrap)

    def choose_import_file(self) -> None:
        selected = filedialog.askopenfilename(
            parent=self,
            title="Choose a spreadsheet",
            filetypes=[
                ("Spreadsheets", "*.csv *.tsv *.xlsx *.xlsm"),
                ("CSV files", "*.csv"),
                ("Tab-separated files", "*.tsv"),
                ("Excel workbooks", "*.xlsx *.xlsm"),
                ("All files", "*"),
            ],
        )
        if selected:
            ImportWizard(self, Path(selected))

    def refresh_decks(self, select_id: Optional[int] = None) -> None:
        self.decks = self.database.list_decks()
        labels = [f"{deck.name} ({deck.card_count} cards)" for deck in self.decks]
        self.deck_id_by_label = {
            f"{deck.name} ({deck.card_count} cards)": deck.id for deck in self.decks
        }
        self.deck_box["values"] = labels

        selected_deck = next((deck for deck in self.decks if deck.id == select_id), None)
        if selected_deck is None and self.decks:
            current_id = self._selected_deck_id()
            selected_deck = next((deck for deck in self.decks if deck.id == current_id), self.decks[0])

        if selected_deck:
            label = f"{selected_deck.name} ({selected_deck.card_count} cards)"
            self.deck_var.set(label)
            self._load_deck(selected_deck)
        else:
            self.deck_var.set("")
            self.cards = []
            self.order = []
            self.position = 0
            self.deck_count_label.configure(text="No decks yet")
            self._render_card()

    def _selected_deck_id(self) -> Optional[int]:
        return self.deck_id_by_label.get(self.deck_var.get())

    def _on_deck_selected(self, _event: object = None) -> None:
        deck_id = self._selected_deck_id()
        deck = next((item for item in self.decks if item.id == deck_id), None)
        if deck:
            self._load_deck(deck)
        self.focus_set()

    def _load_deck(self, deck: Deck) -> None:
        self.cards = self.database.get_cards(deck.id)
        self.deck_count_label.configure(text=f"{len(self.cards)} cards")
        self.round_number = 1
        self._build_order()
        self._render_card()

    def _build_order(self) -> None:
        self.order = list(range(len(self.cards)))
        if self.shuffle_var.get():
            random.shuffle(self.order)
        self.position = 0
        self.answer_visible = False

    def restart_session(self) -> None:
        self.focus_set()
        if not self.cards:
            self._render_card()
            return
        self.round_number = 1
        self._build_order()
        self._render_card()

    def _current_card(self) -> Optional[Flashcard]:
        if not self.cards or not self.order:
            return None
        return self.cards[self.order[self.position]]

    def _render_card(self) -> None:
        card = self._current_card()
        if card is None:
            self.question_label.configure(text="Import a spreadsheet to create your first deck.")
            self.answer_label.configure(text="")
            self.answer_frame.grid_remove()
            self.show_button.configure(state="disabled", text="Show answer")
            self.next_button.configure(state="disabled")
            self.previous_button.configure(state="disabled")
            self.progress_label.configure(text="No flashcards loaded")
            return

        self.question_label.configure(text=card.question)
        self.answer_label.configure(text=card.answer)
        self.answer_frame.grid_remove()
        self.answer_visible = False
        self.show_button.configure(state="normal", text="Show answer")
        self.next_button.configure(state="normal")
        self.previous_button.configure(state="normal" if self.position > 0 else "disabled")
        self.progress_label.configure(
            text=f"Card {self.position + 1} of {len(self.order)}  •  Round {self.round_number}"
        )

    def toggle_answer(self) -> None:
        if not self.cards:
            return
        self.answer_visible = not self.answer_visible
        if self.answer_visible:
            self.answer_frame.grid()
            self.show_button.configure(text="Hide answer")
        else:
            self.answer_frame.grid_remove()
            self.show_button.configure(text="Show answer")

    def next_card(self) -> None:
        if not self.cards:
            return
        if self.position < len(self.order) - 1:
            self.position += 1
        else:
            self.round_number += 1
            self._build_order()
        self._render_card()

    def previous_card(self) -> None:
        if not self.cards or self.position <= 0:
            return
        self.position -= 1
        self._render_card()

    def delete_selected_deck(self) -> None:
        deck_id = self._selected_deck_id()
        deck = next((item for item in self.decks if item.id == deck_id), None)
        if not deck:
            messagebox.showinfo("No deck selected", "Import a spreadsheet before deleting a deck.", parent=self)
            return
        confirmed = messagebox.askyesno(
            "Delete deck",
            f'Delete "{deck.name}" and all {deck.card_count} of its cards?\n\nThis cannot be undone.',
            parent=self,
        )
        if confirmed:
            self.database.delete_deck(deck.id)
            self.refresh_decks()

    def _arrow_shortcut(self, action):
        def handler(_event: object = None) -> Optional[str]:
            if isinstance(self._focused_widget(), ttk.Combobox):
                return None  # arrows change the combobox selection instead
            action()
            return "break"
        return handler

    def _space_shortcut(self, _event: object = None) -> Optional[str]:
        # Let a focused button/checkbox/combobox handle Space itself; otherwise
        # Space would fire twice (widget + window) and cancel itself out.
        if isinstance(self._focused_widget(), (ttk.Button, ttk.Checkbutton, ttk.Combobox)):
            return None
        self.toggle_answer()
        return "break"


def main() -> None:
    os.umask(0o077)  # any file this app creates is private to the current user
    try:
        database = FlashcardDatabase()
    except (sqlite3.Error, OSError, RuntimeError) as exc:
        # Show the problem even when launched from a desktop icon (no terminal).
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(
            "Flashcard Study cannot start",
            f"The flashcard database could not be opened.\n\n{exc}\n\nLocation: {default_database_path()}",
            parent=root,
        )
        root.destroy()
        sys.exit(1)
    FlashcardApp(database).mainloop()


if __name__ == "__main__":
    main()
