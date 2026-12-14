"""Side-by-side compare: photos load upright, zoom/pan stay in step, ticks obey the last-copy guard."""

from PIL import Image, ImageDraw, ImageFilter
from conftest import make_drive

from mediasweep.core.dupes.exact import DupFile, DupGroup, DupResult
from mediasweep.core.scanner import scan
from mediasweep.ui.compare_dialog import CompareDialog, load_image, sharpness
from mediasweep.ui.dupes_view import ExactDupesView


def photo(path, size=(1200, 800), blur=0, orientation=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    im = Image.new("RGB", size, "white")
    d = ImageDraw.Draw(im)
    for i in range(0, size[0], 40):
        d.line([(i, 0), (i, size[1])], fill="black", width=3)
    d.rectangle([size[0] // 3, size[1] // 3, size[0] // 2, size[1] // 2], fill="red")
    if blur:
        im = im.filter(ImageFilter.GaussianBlur(blur))
    exif = Image.Exif()
    if orientation:
        exif[0x0112] = orientation
    im.save(path, "JPEG", quality=92, exif=exif)
    return path


def view_with_groups(tmp_path, stale=False):
    root = tmp_path / "pics"
    d = make_drive(root, "PICS-1", label="Pictures")
    usb = make_drive(tmp_path / "usb", "USB-1", label="USB")
    photo(root / "a/sharp.jpg")
    photo(root / "a/blurry.jpg", size=(600, 400), blur=3)
    photo(root / "b/one.jpg", size=(800, 600))
    photo(tmp_path / "usb/b/two.jpg", size=(800, 600), blur=1)
    entries = {e.path.split("/")[-1]: e for e in scan([str(root), str(tmp_path / "usb")], [d, usb], []).entries}
    g1 = DupGroup(0, "", [DupFile(entries["sharp.jpg"]), DupFile(entries["blurry.jpg"])], kind="similar")
    g2 = DupGroup(0, "", [DupFile(entries["one.jpg"]), DupFile(entries["two.jpg"])], kind="similar")
    view = ExactDupesView(kind="similar")
    view.set_drives([d, usb])
    view.set_result(DupResult(groups=[g1, g2], kind="similar", stale_drives={"USB-1"} if stale else set()))
    return view


def test_load_image_upright_and_sharpness(qtbot, tmp_path):
    p = photo(tmp_path / "rot.jpg", size=(600, 400), orientation=6)   # stored landscape, shown portrait
    pix, real = load_image(str(p))
    assert (pix.width(), pix.height()) == (400, 600) and (real.width(), real.height()) == (400, 600)
    assert sharpness(str(photo(tmp_path / "s.jpg"))) > 3 * sharpness(str(photo(tmp_path / "b.jpg", blur=3)))


def test_compare_zoom_pan_in_step(qtbot, tmp_path):
    view = view_with_groups(tmp_path)
    qtbot.addWidget(view)
    dlg = CompareDialog(view, 0)
    qtbot.addWidget(dlg)
    dlg.show()
    qtbot.waitExposed(dlg)
    a, b = (p.view for p in dlg.panels)
    assert [p.badges.text() for p in dlg.panels] == ["Sharpest · Most pixels", ""]
    a.zoom_by(4.0)
    a.horizontalScrollBar().setValue(a.horizontalScrollBar().maximum())   # pan to the right edge
    assert b.zoom == a.zoom == 4.0
    assert abs(b.fx - a.fx) < 0.02 and a.fx > 0.8
    # same framing although the photos have different resolutions
    ca, cb = a.mapToScene(a.viewport().rect().center()), b.mapToScene(b.viewport().rect().center())
    assert abs(ca.x() / 1200 - cb.x() / 600) < 0.03
    dlg._sync_all(1.0, 0.5, 0.5)                                            # Fit
    assert b.zoom == 1.0


def test_compare_ticks_follow_the_guard(qtbot, tmp_path):
    view = view_with_groups(tmp_path)
    qtbot.addWidget(view)
    dlg = CompareDialog(view, 0)
    qtbot.addWidget(dlg)
    sharp, blurry = dlg.panels
    sharp.keep.click()                                   # keep the sharp one, trash the other
    assert view.selected == {blurry.file.path}
    assert blurry.trash.isChecked() and not sharp.trash.isChecked()
    sharp.trash.setChecked(True)                         # would trash the last copy: refused
    assert view.selected == {blurry.file.path} and not sharp.trash.isChecked()
    assert "must stay" in dlg.notice.text()
    dlg.next_btn.click()
    assert dlg.index == 1 and "Group 2 of 2" in dlg.title.text() and not dlg.next_btn.isEnabled()
    dlg.panels[1].keep.click()
    assert len(view.selected) == 2
    dlg.accept()
    view._rebuild()
    assert "2</b> files marked Trash" in view.ticked.text()


def test_unplugged_drive_photo_cannot_be_kept(qtbot, tmp_path):
    view = view_with_groups(tmp_path, stale=True)
    qtbot.addWidget(view)
    dlg = CompareDialog(view, 1)
    qtbot.addWidget(dlg)
    on_pc, on_usb = dlg.panels
    assert not on_usb.keep.isEnabled() and not on_usb.trash.isEnabled() and on_usb.empty.isVisibleTo(on_usb)
    on_pc.trash.setChecked(True)            # the only connected copy: can't go
    assert view.selected == set()


def test_double_click_opens_compare(qtbot, tmp_path, monkeypatch):
    view = view_with_groups(tmp_path)
    qtbot.addWidget(view)
    opened = []
    monkeypatch.setattr(CompareDialog, "exec", lambda self: opened.append(self.index))
    group2 = view.tree.topLevelItem(1)
    view.tree.setCurrentItem(group2.child(0))
    view.tree.itemDoubleClicked.emit(group2.child(0), 0)
    assert opened == [1]
