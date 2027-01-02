"""An invented 'last sprint' deck with the same building blocks as a real one: labels, bullets, tables,
picture frames, a metrics grid made of boxes, linked PR bullets and hidden slides."""
import io, sys
from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.util import Inches as I, Pt

OLD = "OLDTEXT"

def make(path, team_name="Team Anushan"):
    p = Presentation(); p.slide_width, p.slide_height = I(20), I(11.25)
    def text(s, paras, x, y, w, h, size=24, bold=False):
        tf = s.shapes.add_textbox(I(x), I(y), I(w), I(h)).text_frame; tf.word_wrap = True
        for n, runs in enumerate([paras] if isinstance(paras, str) else paras):
            q = tf.paragraphs[0] if n == 0 else tf.add_paragraph()
            for t in ([runs] if isinstance(runs, (str, tuple)) else runs):
                t = t if isinstance(t, tuple) else (t, bold, None)
                r = q.add_run(); r.text, r.font.size, r.font.bold = t[0], Pt(size), t[1]
                if t[2]: r.hyperlink.address = t[2]
        return tf
    def slide(title, hidden=False):
        s = p.slides.add_slide(p.slide_layouts[6]); s.shapes.add_shape(1, I(0), I(.4), I(12), I(1)).name = "Bar"
        text(s, title, 2, .5, 10, .9, 40, True)
        if hidden: s._element.set("show", "0")
        return s
    def table(s, rows, widths, y=2.2):
        t = s.shapes.add_table(len(rows), len(widths), I(1), I(y), I(sum(widths)), I(.8 * len(rows))).table
        for c, w in enumerate(widths): t.columns[c].width = I(w)
        for r, row in enumerate(rows):
            for c, v in enumerate(row):
                x = t.cell(r, c).text_frame.paragraphs[0].add_run(); x.text = v; x.font.size = Pt(20)
                if r == 0: x.font.color.rgb = RGBColor(200, 90, 30)
    # Cover slide: labels first, then team name box so dump()[0] still gives the labels
    s = p.slides.add_slide(p.slide_layouts[6])
    text(s, [["Sprint Number: ", "96"], ["Date: ", "\xa0", "21", ".", "12.2026"], ["Presented By : ", "\xa0", OLD]], 2, 6, 10, 2)
    if team_name is not None:
        # Three runs: leading space, the name, trailing space — all 37.5 pt, ~5.6 inches wide
        text(s, [[" ", team_name, " "]], 2, 3, 5.6, 1, 37.5)
    text(slide("AGENDA"), ["1. Sprint Goal Recap", "2. Next Steps"], 1, 3, 10, 4)
    s = slide("SPRINT GOAL RECAP"); text(s, [f"{OLD} a goal that is about this long {n}" for n in range(8)], 2, 2, 16, 6)
    text(s, [[" ", "START:\xa0 ", "14.12.2026"], ["END :", "\xa018.12.2026"]], 2, 9, 5, 1)
    table(slide("Planned vs Delivered Work"), [["PLANNED WORK", "STATUS"], [f"{OLD} one", "Resolved"], [f"{OLD} two", "Active"]], [13, 3])
    b = io.BytesIO(); Image.new("RGB", (800, 400), "red").save(b, "PNG")
    for frames in ([(1, 3, 7, 4), (9, 3, 7, 4)], [(2, 3, 12, 6)]):
        s = slide("Feature Demonstration"); text(s, OLD + " caption", 1, 1.8, 15, .6)
        for x, y, w, h in frames: s.shapes.add_picture(io.BytesIO(b.getvalue()), I(x), I(y), I(w), I(h))
    text(slide("KNOWN ISSUES / LIMITATIONS", True), [("Known Issue", True, None), OLD, "", ("Limitation", True, None), OLD], 1, 2.5, 12, 6)
    text(slide("Challenges & Resolutions", True), [("Challenge", True, None), OLD, ("Resolution", True, None), OLD], 1, 2.5, 12, 6)
    s = slide("Metrics & Progress Summary"); s.shapes.add_shape(1, I(1.8), I(3), I(15), I(3)).name = "Frame"
    for r, row in enumerate([["Name", "Dev", "Analysis", "Test", "KT", "Docs", "Meet", "Total"], [OLD] + ["9"] * 7, [OLD] + ["9"] * 7]):
        for c, v in enumerate(row): text(s, v, 2 + c * 1.8, 3.3 + r * .8, 1.6, .5, 14)
    link = "https://dev.azure.com/o/p/_workitems/edit/1"
    for n in range(2): table(slide("ABCD UAT - Booking Form Bugs"), [["Issue ID", "Bug", "Status"], ["ISS1", OLD, "Active"]], [3, 12, 2])
    s = slide("ABCD UAT - Booking Form"); text(s, "Tasks & bugs created by ourself", 1, 1.6, 9, .5); table(s, [["Issue ID", "Bug", "Status"], ["Bug 1", OLD, "Active"]], [3, 12, 2])
    table(slide("Bugs / Tasks - Assigned"), [["Issue ID", "Bug", "Status"], ["Bug 1", OLD, "Active"]], [3, 12, 2])
    for n in range(2): text(slide("PR- Pending"), [("Target to old", True, None), [("Pull Request 80144", False, link + "?" + OLD), f": {OLD}"]], 1, 2, 17, 6, 18)
    table(slide("Next Steps"), [["Task / Feature", "Description", "Owner", "Priority", "Delivery date"], [OLD, "", "EveryOne", "High", "25/12/2026"]], [5, 6, 2, 2, 2])
    # Last slide: big thank-you heading + a line that mentions "team" but must not be touched
    s_last = p.slides.add_slide(p.slide_layouts[6])
    text(s_last, "THANK YOU", 5, 4, 8, 2)
    text(s_last, "A big Thank you to the entire team", 1, 6, 16, 1)
    p.save(path)
if __name__ == "__main__": make(sys.argv[1])
