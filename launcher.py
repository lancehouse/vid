#!/usr/bin/env python3
"""Video launcher: Record (Snapshot) → Trim (VideoTrimmer) → Compare (Identity)."""

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
gi.require_version('Gst', '1.0')
gi.require_version('GstPbutils', '1.0')
gi.require_version('GnomeDesktop', '4.0')
gi.require_version('Pango', '1.0')
gi.require_version('Gdk', '4.0')

from gi.repository import (
    Gtk, Adw, Gst, GstPbutils, GnomeDesktop,
    GLib, Gio, Gdk, Pango,
)

import os
import sys
import threading
from pathlib import Path
from datetime import date

Gst.init(None)

WATCH_DIR  = Path.home() / 'Videos' / 'Camera'
VIDEO_EXTS = {'.mp4', '.mkv', '.webm', '.mov', '.avi', '.ogv'}
THUMB_W    = 168
THUMB_H    = 95   # ~16:9

TRIMMER_APP  = 'org.gnome.gitlab.YaLTeR.VideoTrimmer'
IDENTITY_APP = 'org.gnome.gitlab.YaLTeR.Identity'

SHORTCUTS_XML = """\
<?xml version="1.0" encoding="UTF-8"?>
<interface>
  <object class="GtkShortcutsWindow" id="help_overlay">
    <child>
      <object class="GtkShortcutsSection">
        <property name="section-name">main</property>
        <child>
          <object class="GtkShortcutsGroup">
            <property name="title">Videos</property>
            <child>
              <object class="GtkShortcutsShortcut">
                <property name="title">Record New Video</property>
                <property name="accelerator">&lt;Control&gt;r</property>
              </object>
            </child>
            <child>
              <object class="GtkShortcutsShortcut">
                <property name="title">Trim Selected</property>
                <property name="accelerator">&lt;Control&gt;t</property>
              </object>
            </child>
            <child>
              <object class="GtkShortcutsShortcut">
                <property name="title">Compare Selected</property>
                <property name="accelerator">&lt;Control&gt;k</property>
              </object>
            </child>
            <child>
              <object class="GtkShortcutsShortcut">
                <property name="title">Rename Selected</property>
                <property name="accelerator">F2</property>
              </object>
            </child>
            <child>
              <object class="GtkShortcutsShortcut">
                <property name="title">Delete Selected</property>
                <property name="accelerator">Delete</property>
              </object>
            </child>
          </object>
        </child>
        <child>
          <object class="GtkShortcutsGroup">
            <property name="title">Window</property>
            <child>
              <object class="GtkShortcutsShortcut">
                <property name="title">Toggle Fullscreen</property>
                <property name="accelerator">F11</property>
              </object>
            </child>
            <child>
              <object class="GtkShortcutsShortcut">
                <property name="title">Quit</property>
                <property name="accelerator">&lt;Control&gt;q</property>
              </object>
            </child>
          </object>
        </child>
      </object>
    </child>
  </object>
</interface>
"""


# ---------------------------------------------------------------------------
# Helpers (run from background threads — no GTK calls except via idle_add)
# ---------------------------------------------------------------------------

def format_duration(ns: int) -> str:
    if ns <= 0:
        return '?'
    s = int(ns // 1_000_000_000)
    m, s = divmod(s, 60)
    h, m = divmod(m, 60)
    return f'{h}:{m:02d}:{s:02d}' if h else f'{m}:{s:02d}'


def probe_duration(path: Path) -> int:
    try:
        disc = GstPbutils.Discoverer.new(5 * Gst.SECOND)
        info = disc.discover_uri(Gio.File.new_for_path(str(path)).get_uri())
        return info.get_duration()
    except Exception:
        return -1


def load_thumbnail(
    path: Path,
    factory: GnomeDesktop.DesktopThumbnailFactory,
) -> str | None:
    uri   = Gio.File.new_for_path(str(path)).get_uri()
    mtime = int(os.path.getmtime(path))
    cached = factory.lookup(uri, mtime)
    if cached:
        return cached
    try:
        mime, _ = Gio.content_type_guess(str(path), None)
        pixbuf  = factory.generate_thumbnail(uri, mime)
        if pixbuf:
            factory.save_thumbnail(pixbuf, uri, mtime)
            return factory.lookup(uri, mtime)
    except Exception:
        pass
    return None


# ---------------------------------------------------------------------------
# Widgets
# ---------------------------------------------------------------------------

def _accel_button(label: str, hint: str) -> Gtk.Button:
    """Button whose label is followed by a short dimmed key hint (e.g. '^+R')."""
    btn = Gtk.Button()
    box = Gtk.Box(spacing=6)
    box.set_valign(Gtk.Align.CENTER)
    box.append(Gtk.Label(label=label))
    lbl = Gtk.Label(label=hint)
    lbl.add_css_class('dim-label')
    lbl.add_css_class('caption')
    box.append(lbl)
    btn.set_child(box)
    return btn


class VideoCard(Gtk.Box):
    """File card: thumbnail + duration (prominent) + filename (small)."""

    def __init__(self, path: Path):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.path = path
        self.add_css_class('card')
        self.set_size_request(THUMB_W + 12, -1)
        self.set_margin_top(6)
        self.set_margin_bottom(6)
        self.set_margin_start(6)
        self.set_margin_end(6)

        self._thumb = Gtk.Picture()
        self._thumb.set_size_request(THUMB_W, THUMB_H)
        self._thumb.set_content_fit(Gtk.ContentFit.COVER)
        self.append(self._thumb)

        meta = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        meta.set_margin_top(6)
        meta.set_margin_bottom(6)
        meta.set_margin_start(6)
        meta.set_margin_end(6)

        self._dur_label = Gtk.Label(label='…')
        self._dur_label.add_css_class('title-4')
        self._dur_label.set_halign(Gtk.Align.CENTER)
        meta.append(self._dur_label)

        name_label = Gtk.Label(label=path.name)
        name_label.add_css_class('caption')
        name_label.set_halign(Gtk.Align.CENTER)
        name_label.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        name_label.set_max_width_chars(22)
        name_label.set_tooltip_text(path.name)
        meta.append(name_label)

        self.append(meta)

    def set_thumbnail(self, thumb_path: str | None) -> None:
        if thumb_path:
            try:
                self._thumb.set_paintable(Gdk.Texture.new_from_filename(thumb_path))
            except Exception:
                pass

    def set_duration(self, ns: int) -> None:
        self._dur_label.set_label(format_duration(ns))


# ---------------------------------------------------------------------------
# Main window
# ---------------------------------------------------------------------------

class GalleryWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application):
        super().__init__(application=app, title='Video Launcher')
        self.set_default_size(960, 680)

        self._factory = GnomeDesktop.DesktopThumbnailFactory.new(
            GnomeDesktop.DesktopThumbnailSize.LARGE
        )
        self._busy = False

        # Shortcuts help overlay (Ctrl+?)
        builder = Gtk.Builder.new_from_string(SHORTCUTS_XML, -1)
        self.set_help_overlay(builder.get_object('help_overlay'))

        # GActions — buttons and hotkeys both trigger these
        actions = {
            'record':  self._on_record,
            'trim':    self._on_trim,
            'compare': self._on_compare,
            'rename':  self._on_rename,
            'delete':  self._on_delete,
        }
        for name, cb in actions.items():
            action = Gio.SimpleAction.new(name, None)
            action.connect('activate', cb)
            self.add_action(action)

        fs_action = Gio.SimpleAction.new('fullscreen', None)
        fs_action.connect('activate', self._on_fullscreen)
        self.add_action(fs_action)

        accels = {
            'win.record':     ['<Control>r'],
            'win.trim':       ['<Control>t'],
            'win.compare':    ['<Control>k'],
            'win.rename':     ['F2'],
            'win.delete':     ['Delete'],
            'win.fullscreen': ['F11'],
            'app.quit':       ['<Control>q'],
        }
        for action_name, keys in accels.items():
            app.set_accels_for_action(action_name, keys)

        # Header bar
        header = Adw.HeaderBar()

        self._btn_record  = _accel_button('Record New', '^+R')
        self._btn_trim    = _accel_button('Trim',       '^+T')
        self._btn_compare = _accel_button('Compare',    '^+K')
        self._btn_rename  = _accel_button('Rename',     'F2')
        self._btn_delete  = _accel_button('Delete',     'Del')

        self._btn_record.add_css_class('suggested-action')
        self._btn_delete.add_css_class('destructive-action')

        self._btn_record.set_action_name('win.record')
        self._btn_trim.set_action_name('win.trim')
        self._btn_compare.set_action_name('win.compare')
        self._btn_rename.set_action_name('win.rename')
        self._btn_delete.set_action_name('win.delete')

        self._btn_trim.set_sensitive(False)
        self._btn_compare.set_sensitive(False)
        self._btn_rename.set_sensitive(False)
        self._btn_delete.set_sensitive(False)

        left_box = Gtk.Box(spacing=6)
        left_box.append(self._btn_rename)
        left_box.append(self._btn_delete)
        header.pack_start(left_box)

        right_box = Gtk.Box(spacing=6)
        right_box.append(self._btn_record)
        right_box.append(self._btn_trim)
        right_box.append(self._btn_compare)
        header.pack_end(right_box)

        # Gallery
        self._flowbox = Gtk.FlowBox()
        self._flowbox.set_selection_mode(Gtk.SelectionMode.MULTIPLE)
        self._flowbox.set_homogeneous(False)
        self._flowbox.set_max_children_per_line(20)
        self._flowbox.set_activate_on_single_click(False)
        self._flowbox.connect('selected-children-changed', self._on_selection_changed)

        scroll = Gtk.ScrolledWindow()
        scroll.set_vexpand(True)
        scroll.set_child(self._flowbox)

        view = Adw.ToolbarView()
        view.add_top_bar(header)
        view.set_content(scroll)
        self.set_content(view)

        self.rescan()

    # --- Gallery management ---

    def rescan(self) -> None:
        child = self._flowbox.get_first_child()
        while child:
            nxt = child.get_next_sibling()
            self._flowbox.remove(child)
            child = nxt

        try:
            entries = sorted(
                (p for p in WATCH_DIR.iterdir() if p.suffix.lower() in VIDEO_EXTS),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
        except FileNotFoundError:
            entries = []

        last_day: date | None = None
        for path in entries:
            day = date.fromtimestamp(path.stat().st_mtime)
            if last_day is not None and day != last_day:
                self._add_separator()
            last_day = day
            self._add_card(path)

    def _add_card(self, path: Path) -> None:
        card = VideoCard(path)
        self._flowbox.append(card)
        threading.Thread(target=self._probe, args=(card,), daemon=True).start()

    def _add_separator(self) -> None:
        sep = Gtk.Separator(orientation=Gtk.Orientation.VERTICAL)
        sep.set_size_request(1, -1)
        sep.set_vexpand(True)
        sep.set_margin_top(12)
        sep.set_margin_bottom(12)
        sep.set_margin_start(4)
        sep.set_margin_end(4)
        self._flowbox.append(sep)

    def _probe(self, card: VideoCard) -> None:
        thumb_path = load_thumbnail(card.path, self._factory)
        dur        = probe_duration(card.path)
        GLib.idle_add(card.set_thumbnail, thumb_path)
        GLib.idle_add(card.set_duration, dur)

    # --- Selection ---

    def _on_selection_changed(self, _fb) -> None:
        n = len(self._selected_paths())
        busy = self._busy
        self._btn_trim.set_sensitive(n == 1 and not busy)
        self._btn_compare.set_sensitive(2 <= n <= 3 and not busy)
        self._btn_rename.set_sensitive(n == 1 and not busy)
        self._btn_delete.set_sensitive(n >= 1 and not busy)

    def _selected_paths(self) -> list[Path]:
        return [
            c.get_child().path
            for c in self._flowbox.get_selected_children()
            if isinstance(c.get_child(), VideoCard)
        ]

    # --- Subprocess management ---

    def _launch_snapshot(self, on_exit=None) -> None:
        self._set_busy(True)
        try:
            proc = Gio.Subprocess.new(['snapshot'], Gio.SubprocessFlags.NONE)
        except GLib.Error as e:
            print(f'launch failed: snapshot: {e}', file=sys.stderr)
            self._set_busy(False)
            return
        def _wait():
            try: proc.wait(None)
            except Exception: pass
            GLib.idle_add(self._after_launch, on_exit)
        threading.Thread(target=_wait, daemon=True).start()

    def _launch(self, app_id: str, *files: str, on_exit=None) -> None:
        self._set_busy(True)
        cmd = ['flatpak', 'run']
        if files:
            cmd.append('--file-forwarding')
        cmd.append(app_id)
        for f in files:
            cmd.extend(['@@', f, '@@'])
        try:
            proc = Gio.Subprocess.new(cmd, Gio.SubprocessFlags.NONE)
        except GLib.Error as e:
            print(f'launch failed: {e}', file=sys.stderr)
            self._set_busy(False)
            return
        def _wait():
            try: proc.wait(None)
            except Exception: pass
            GLib.idle_add(self._after_launch, on_exit)
        threading.Thread(target=_wait, daemon=True).start()

    def _after_launch(self, on_exit) -> bool:
        self._set_busy(False)
        if on_exit:
            on_exit()
        return GLib.SOURCE_REMOVE

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._btn_record.set_sensitive(not busy)
        self._on_selection_changed(self._flowbox)

    def _dir_snapshot(self) -> set[Path]:
        if not WATCH_DIR.exists():
            return set()
        return {p for p in WATCH_DIR.iterdir() if p.suffix.lower() in VIDEO_EXTS}

    # --- Action handlers ---

    def _on_record(self, _action, _param) -> None:
        before = self._dir_snapshot()
        def after_snapshot():
            new = sorted(self._dir_snapshot() - before, key=lambda p: p.stat().st_mtime)
            if new:
                self._launch(TRIMMER_APP, str(new[-1]), on_exit=self.rescan)
            else:
                self.rescan()
        self._launch_snapshot(on_exit=after_snapshot)

    def _on_trim(self, _action, _param) -> None:
        paths = self._selected_paths()
        if len(paths) == 1:
            self._launch(TRIMMER_APP, str(paths[0]), on_exit=self.rescan)

    def _on_compare(self, _action, _param) -> None:
        paths = self._selected_paths()
        if 2 <= len(paths) <= 3:
            self._launch(IDENTITY_APP, *(str(p) for p in paths))

    def _on_rename(self, _action, _param) -> None:
        paths = self._selected_paths()
        if len(paths) != 1:
            return
        path = paths[0]

        entry = Gtk.Entry()
        entry.set_text(path.stem)
        entry.set_activates_default(True)

        dialog = Adw.AlertDialog.new('Rename Video', None)
        dialog.set_extra_child(entry)
        dialog.add_response('cancel', 'Cancel')
        dialog.add_response('rename', 'Rename')
        dialog.set_default_response('rename')
        dialog.set_close_response('cancel')
        dialog.connect('response', self._confirm_rename, path, entry)
        dialog.present(self)
        entry.grab_focus()
        entry.select_region(0, len(path.stem))

    def _confirm_rename(self, _dialog, response: str, path: Path, entry: Gtk.Entry) -> None:
        if response != 'rename':
            return
        new_stem = entry.get_text().strip()
        if not new_stem or new_stem == path.stem:
            return
        try:
            path.rename(path.with_name(new_stem + path.suffix))
        except OSError as e:
            print(f'rename failed: {e}', file=sys.stderr)
        self.rescan()

    def _on_delete(self, _action, _param) -> None:
        paths = self._selected_paths()
        if not paths:
            return
        if len(paths) == 1:
            title = 'Delete Video?'
            body  = paths[0].name
        else:
            title = f'Delete {len(paths)} Videos?'
            body  = 'This cannot be undone.'

        dialog = Adw.AlertDialog.new(title, body)
        dialog.add_response('cancel', 'Cancel')
        dialog.add_response('delete', 'Delete')
        dialog.set_response_appearance('delete', Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response('cancel')
        dialog.set_close_response('cancel')
        dialog.connect('response', self._confirm_delete, paths)
        dialog.present(self)

    def _on_fullscreen(self, _action, _param) -> None:
        if self.is_fullscreen():
            self.unfullscreen()
        else:
            self.fullscreen()

    def _confirm_delete(self, _dialog, response: str, paths: list[Path]) -> None:
        if response != 'delete':
            return
        for path in paths:
            try:
                path.unlink()
            except OSError as e:
                print(f'delete failed: {e}', file=sys.stderr)
        self.rescan()


# ---------------------------------------------------------------------------
# Application
# ---------------------------------------------------------------------------

class VideoLauncherApp(Adw.Application):
    def __init__(self):
        super().__init__(application_id='dev.local.VideoLauncher')
        action = Gio.SimpleAction.new('quit', None)
        action.connect('activate', lambda *_: self.quit())
        self.add_action(action)

    def do_activate(self):
        GalleryWindow(self).present()


def main():
    WATCH_DIR.mkdir(parents=True, exist_ok=True)
    app = VideoLauncherApp()
    sys.exit(app.run(sys.argv))


if __name__ == '__main__':
    main()
