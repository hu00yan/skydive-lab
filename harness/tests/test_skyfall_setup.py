"""The live eval's starting state: created, verified, and rebuilt when broken."""

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from harness.driver_macos import MacDriver
from harness.skyfall_setup import (SetupError, clear_flows, ensure_files, prepare,
                                   restore_document, verify, verify_files)
from harness.tests.test_driver import FakeAX, FakeDisplay, FakeEvents, FakeIdle, FakeSession, node


def spec_for(folder: Path) -> dict:
    return {
        "folder": str(folder),
        "files": {"alpha.txt": "alpha\n", "beta.txt": "beta\n"},
        "empty_files": ["scratch.txt"],
        "directories": ["archive"],
        "remove_stale": ["gamma.txt", "gamma", "wave4-scratch"],
        "remove_globs": ["Pasted *.fileloc"],
        "clear_flows": False,
    }


class FileStateTests(unittest.TestCase):
    def test_ensure_creates_the_state_and_verify_accepts_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "scratch"
            spec = spec_for(folder)
            ensure_files(spec)
            self.assertEqual((folder / "alpha.txt").read_text(), "alpha\n")
            self.assertEqual((folder / "scratch.txt").stat().st_size, 0)
            self.assertTrue((folder / "archive").is_dir())
            self.assertEqual(verify_files(spec), [])

    def test_verify_names_each_gap(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "scratch"
            spec = spec_for(folder)
            ensure_files(spec)
            (folder / "alpha.txt").unlink()
            (folder / "scratch.txt").write_text("leftover")
            (folder / "gamma.txt").write_text("old rename")
            (folder / "Pasted 2026-12-26 at 12.15.36 AM.fileloc").write_text("x")
            problems = "; ".join(verify_files(spec))
            self.assertIn("alpha.txt", problems)
            self.assertIn("not empty: scratch.txt", problems)
            self.assertIn("gamma.txt", problems)
            self.assertIn(".fileloc", problems)

    def test_ensure_removes_the_previous_pass_leavings(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "scratch"
            spec = spec_for(folder)
            ensure_files(spec)
            (folder / "gamma.txt").write_text("renamed")
            (folder / "wave4-scratch").mkdir()
            (folder / "Pasted a.fileloc").write_text("x")
            (folder / "scratch.txt").write_text("typed last pass")
            report = ensure_files(spec)
            self.assertNotIn("gamma.txt", [p.name for p in folder.iterdir()])
            self.assertNotIn("wave4-scratch", [p.name for p in folder.iterdir()])
            self.assertNotIn("Pasted a.fileloc", [p.name for p in folder.iterdir()])
            self.assertEqual((folder / "scratch.txt").stat().st_size, 0)
            self.assertIn("gamma.txt", report["removed"])
            self.assertEqual(verify_files(spec), [])


class FlowLibraryTests(unittest.TestCase):
    def test_clear_flows_empties_the_flow_table_after_backing_up(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "memory.sqlite3"
            con = sqlite3.connect(db)
            con.execute("CREATE TABLE flows (name TEXT)")
            con.executemany("INSERT INTO flows VALUES (?)", [("a",), ("b",)])
            con.commit()
            con.close()
            out = clear_flows(db, backup_dir=Path(tmp) / "backup")
            self.assertEqual(out["removed"], 2)
            self.assertTrue(Path(out["backup"]).exists())
            con = sqlite3.connect(db)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM flows").fetchone()[0], 0)
            con.close()


class WindowStateTests(unittest.TestCase):
    def _finder_tree(self, title="skyfall-eval", view_value=1.0):
        icon = node("AXRadioButton", title="icon view", value=view_value, pos=(60, 30),
                    size=(20, 20))
        listv = node("AXRadioButton", title="list view", value=0.0, pos=(90, 30),
                     size=(20, 20))
        win = node("AXWindow", title=title, size=(800, 500), children=[icon, listv])
        win["subrole"] = "AXStandardWindow"
        return win, icon

    def _driver(self, windows):
        ax = FakeAX(name="Finder", windows=windows)
        return MacDriver(ax=ax, events=FakeEvents(), display=FakeDisplay(),
                         idle=FakeIdle(3600), session=FakeSession(locked=False),
                         probe_capture=False, allow_foreground=True)

    def test_verify_passes_for_the_declared_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "scratch"
            spec = spec_for(folder)
            ensure_files(spec)
            win, _icon = self._finder_tree()
            spec["finder_window"] = {"path": str(folder), "title": "skyfall-eval",
                                     "view": "icon view"}
            spec["textedit_document"] = str(folder / "scratch.txt")
            textedit_win = node("AXWindow", title="scratch.txt", size=(600, 400))
            textedit_win["subrole"] = "AXStandardWindow"
            # Multi-app fake: pid_named must answer for both Finder and TextEdit.
            driver = _TwoAppDriver([win], [textedit_win])
            self.assertEqual(verify(spec, driver), [])

    def test_verify_catches_a_front_recents_window_and_wrong_view(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "scratch"
            spec = spec_for(folder)
            ensure_files(spec)
            skyfall, _icon = self._finder_tree(view_value=0.0)
            recents, _ = self._finder_tree(title="Recents")
            spec["finder_window"] = {"path": str(folder), "title": "skyfall-eval",
                                     "view": "icon view"}
            problems = "; ".join(verify(spec, _TwoAppDriver([recents, skyfall], [])))
            self.assertIn("extra Finder windows", problems)
            self.assertIn("front window is 'Recents'", problems)
            problems = "; ".join(verify(spec, _TwoAppDriver([skyfall], [])))
            self.assertIn("not in 'icon view'", problems)
            self.assertNotIn("front window is", problems)

    def test_verify_names_a_missing_panel_and_missing_textedit_doc(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "scratch"
            spec = spec_for(folder)
            ensure_files(spec)
            skyfall, _icon = self._finder_tree()
            panel = node("AXWindow", title="View Options", size=(300, 200))
            panel["subrole"] = "AXDialog"
            spec["finder_window"] = {"path": str(folder), "title": "skyfall-eval",
                                     "view": "icon view"}
            spec["textedit_document"] = str(folder / "scratch.txt")
            problems = "; ".join(verify(spec, _TwoAppDriver([skyfall], [])))
            self.assertIn("TextEdit must have exactly one window", problems)
            problems = "; ".join(verify(spec, _TwoAppDriver([panel, skyfall], [])))
            self.assertIn("Finder panels open", problems)

    def test_prepare_refuses_when_the_state_cannot_be_recreated(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "scratch"
            spec = spec_for(folder)
            spec["finder_window"] = {"path": str(folder), "title": "skyfall-eval",
                                     "view": "icon view"}
            ensure_files(spec)

            class NoWindows:
                pass

            with self.assertRaises(SetupError):
                # No AX at all: reset_finder cannot even see the app's windows.
                prepare(spec, NoWindows(), run=lambda *a, **k: None,
                        wait=lambda s: None)


class DocumentResetTests(unittest.TestCase):
    def _doc_window(self, text=""):
        area = node("AXTextArea", value=text, pos=(10, 60), size=(500, 300),
                    actions=())
        win = node("AXWindow", title="scratch.txt", pos=(0, 0), size=(600, 400),
                   children=[area])
        win["subrole"] = "AXStandardWindow"
        return win

    def test_verify_flags_text_left_in_the_scratch_document(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "scratch"
            spec = spec_for(folder)
            ensure_files(spec)
            spec["textedit_document"] = str(folder / "scratch.txt")
            driver = _TwoAppDriver([], [self._doc_window("Wave4 line one")])
            problems = "; ".join(verify(spec, driver))
            self.assertIn("not empty", problems)

    def test_restore_document_empties_the_file_and_requires_an_empty_editor(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "scratch"
            spec = spec_for(folder)
            ensure_files(spec)
            (folder / "scratch.txt").write_text("Wave4 line one")
            spec["textedit_document"] = str(folder / "scratch.txt")
            windows = [self._doc_window("Wave4 line one")]
            driver = _TwoAppDriver([], windows)

            def stale(*_a, **_k):
                return {"document": str(folder / "scratch.txt")}

            with mock.patch("harness.skyfall_setup.reset_textedit", stale):
                with self.assertRaises(SetupError) as caught:
                    restore_document(spec, driver)
            self.assertIn("not empty", str(caught.exception))
            self.assertEqual((folder / "scratch.txt").stat().st_size, 0)

            def reopen(*_a, **_k):
                windows[:] = [self._doc_window("")]
                return {"document": str(folder / "scratch.txt")}

            with mock.patch("harness.skyfall_setup.reset_textedit", reopen):
                report = restore_document(spec, driver)
            self.assertEqual(report["textedit"]["document"], str(folder / "scratch.txt"))

    def test_restore_document_leaves_the_previous_tasks_files_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "scratch"
            spec = spec_for(folder)
            ensure_files(spec)
            (folder / "gamma.txt").write_text("renamed\n")
            (folder / "wave4-scratch").mkdir()
            (folder / "scratch.txt").write_text("Wave4 line one")
            spec["textedit_document"] = str(folder / "scratch.txt")
            driver = _TwoAppDriver([], [self._doc_window("")])

            def reopen(*_a, **_k):
                return {"document": str(folder / "scratch.txt")}

            with mock.patch("harness.skyfall_setup.reset_textedit", reopen):
                report = restore_document(spec, driver)
            self.assertEqual((folder / "scratch.txt").stat().st_size, 0)
            self.assertEqual((folder / "gamma.txt").read_text(), "renamed\n")
            self.assertTrue((folder / "wave4-scratch").is_dir())
            self.assertEqual(report["emptied"], str(folder / "scratch.txt"))


class _TwoAppAX:
    def __init__(self, apps):
        self.apps = apps  # name -> {"pid": int, "windows": [...]}

    def trusted(self):
        return True

    def pid_named(self, name):
        for app, data in self.apps.items():
            if app.lower() == name.lower():
                return data["pid"]
        return None

    def app(self, pid):
        for name, data in self.apps.items():
            if data["pid"] == pid:
                return {"role": "AXApplication", "title": name, "windows": data["windows"],
                        "children": data["windows"], "pos": (0, 0), "size": (0, 0)}
        return None

    def attr(self, element, name):
        if name == "AXRole":
            return element.get("role")
        if name == "AXTitle":
            return element.get("title")
        if name == "AXDescription":
            return element.get("desc")
        if name == "AXValue":
            return element.get("value")
        if name == "AXPosition":
            if element.get("pos") is None:
                return None
            return ("point", *element["pos"])
        if name == "AXSize":
            if element.get("size") is None:
                return None
            return ("size", *element["size"])
        if name == "AXSubrole":
            return element.get("subrole")
        if name == "AXChildren":
            return element.get("children", [])
        if name == "AXWindows":
            return element.get("windows", [])
        if name == "AXFocused":
            return False
        return None

    def children(self, element):
        return element.get("children", [])

    def actions(self, element):
        return element.get("actions", [])

    def perform(self, element, action="AXPress"):
        if action == "AXRaise":
            for data in self.apps.values():
                wins = data["windows"]
                for index, win in enumerate(wins):
                    if win is element:
                        wins.insert(0, wins.pop(index))
                        break
        return 0


class _TwoAppDriver:
    """A driver shell with just the pieces setup.verify reads."""

    def __init__(self, finder_windows, textedit_windows):
        self.ax = _TwoAppAX({"Finder": {"pid": 100, "windows": finder_windows},
                             "TextEdit": {"pid": 200, "windows": textedit_windows}})
        self.allow_foreground = True
        self.settle = 0.0

    def capabilities(self):
        from harness.driver import Capabilities
        return Capabilities("fake", True, True, True)

    def elements(self, *, depth=8, limit=400, app=None, window=None):
        from harness.driver_macos import MacDriver
        real = MacDriver(ax=self.ax, events=FakeEvents(), display=FakeDisplay(),
                         idle=FakeIdle(3600), session=FakeSession(locked=False),
                         probe_capture=False, allow_foreground=True)
        return real.elements(depth=depth, limit=limit, app=app, window=window)


class SafariPageTests(unittest.TestCase):
    def _driver(self, url):
        from harness.elements import Element

        class FakeSafari:
            def elements(self, app=None, **kw):
                return [Element("window", "Skyfall Safari Lab", 0, 0, 900, 600, "ax"),
                        Element("field", "smart search field", 100, 20, 400, 24, "ax",
                                meta={"value": url})]

        return FakeSafari()

    def test_the_page_is_read_from_the_address_field_not_the_title(self):
        from harness import skyfall_setup
        from pathlib import Path

        target = Path("/tmp/safari-lab/index.html")
        self.assertTrue(skyfall_setup._safari_on_page(
            self._driver("file:///tmp/safari-lab/index.html"), "Skyfall Safari Lab", target))
        self.assertFalse(skyfall_setup._safari_on_page(
            self._driver("http://n31.localhost:8791/notify.html"), "Skyfall Safari Lab", target))
        self.assertFalse(skyfall_setup._safari_on_page(
            self._driver(""), "Skyfall Safari Lab", target))

    def test_reset_safari_reopens_a_window_left_on_another_page(self):
        from harness import skyfall_setup
        from harness.elements import Element
        from pathlib import Path

        reopened = []

        class FakeSafariDriver:
            def __init__(self):
                self.pages = ["notify.html"]
                self.ax = mock.Mock()
                self.ax.attr.return_value = "close-button"
                self.ax.perform.side_effect = self._close

            def _close(self, _button, _action):
                self.pages = []

            def elements(self, app=None, **kw):
                url = "" if not self.pages else f"http://n31.localhost:8791/{self.pages[0]}"
                return [Element("field", "smart search field", 100, 20, 400, 24, "ax",
                                meta={"value": url})]

        driver = FakeSafariDriver()
        spec = {"safari_window": {"path": "/tmp/safari-lab/index.html",
                                  "title": "Skyfall Safari Lab"}}

        def fake_run(cmd, **kw):
            reopened.append(cmd)
            driver.pages = ["index.html"]

        with mock.patch.object(skyfall_setup, "_standard_windows",
                               lambda d, app: [{"title": "Skyfall Safari Lab",
                                                "standard": True, "handle": "win"}]), \
                mock.patch.object(skyfall_setup, "_wait_for_window", lambda *a, **k: True), \
                mock.patch.object(skyfall_setup, "_raise_window", lambda *a, **k: None):
            report = skyfall_setup.reset_safari(spec, driver, run=fake_run,
                                                wait=lambda s: None)
        self.assertTrue(reopened, "a window on notify.html must be closed and reopened")
        self.assertTrue(report["created"])
        self.assertEqual(driver.pages, ["index.html"])


class TextEditAlertTests(unittest.TestCase):
    def test_the_autosave_alert_is_reverted_to_the_file_on_disk(self):
        from harness import skyfall_setup
        from harness.elements import Element

        class FakeTextEdit:
            def __init__(self):
                self.pressed = []

            def elements(self, app=None, **kw):
                return [Element("button", "Revert", 570, 358, 93, 30, "ax"),
                        Element("button", "Save Anyway", 669, 358, 134, 30, "ax")]

            def press(self, element):
                self.pressed.append(element.label)
                return {"pressed": element.label}

        driver = FakeTextEdit()
        self.assertTrue(skyfall_setup._revert_textedit_alert(driver, lambda s: None))
        self.assertEqual(driver.pressed, ["Revert"])


class NotesResetTests(unittest.TestCase):
    def test_an_existing_note_is_rewritten_to_the_fixture_body(self):
        from harness import skyfall_setup
        from harness.elements import Element

        class FakeNotes:
            def __init__(self):
                self.body = "skyfall-eval-scratch\nskyfall base line\nextra typed last pass"
                self.typed, self.keys, self.clicks = [], [], []

            def elements(self, app=None, **kw):
                return [Element("text", self.body, 10, 10, 200, 20, "ax"),
                        Element("editor", self.body, 10, 60, 400, 300, "ax")]

            def click(self, x, y, **kw):
                self.clicks.append((x, y))
                return {}

            def key(self, combo):
                self.keys.append(combo)
                return {}

            def type_text(self, text):
                self.typed.append(text)
                self.body = text
                return {}

        driver = FakeNotes()
        spec = {"notes_scratch": {"title": "skyfall-eval-scratch",
                                  "body": "skyfall base line"}}
        with mock.patch.object(skyfall_setup, "_standard_windows",
                               lambda d, app: [{"title": "Notes", "standard": True}]):
            report = skyfall_setup.reset_notes(spec, driver, wait=lambda s: None)
        self.assertTrue(report["scratch_reset"])
        self.assertEqual(driver.keys, ["cmd+a"])
        self.assertEqual(driver.typed, ["skyfall-eval-scratch\nskyfall base line"])
        self.assertNotIn("extra typed last pass", driver.body)


if __name__ == "__main__":
    unittest.main()
