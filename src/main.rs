//! findings: the candidates a search found in public raw data, what killed
//! the rest, and how far to trust it. It only reads what the search step
//! (run.py) wrote to ~/.findings/<dataset>/; it never searches itself.

use crust::style;
use crust::{seq, Crust, Cursor, Input, Pane, Popup};
use serde_json::Value;
use std::io::Write;
use std::path::{Path, PathBuf};

const VERSION: &str = env!("CARGO_PKG_VERSION");
const RUST_RGB: (u8, u8, u8) = (222, 120, 60);
const ERR_RGB: (u8, u8, u8) = (230, 110, 100);
/// The views: every candidate, the open ones, then each fate.
const VIEWS: [&str; 5] = ["open", "known", "chance", "fault", "all"];
const LIST_W: u16 = 50;

fn fate_rgb(fate: &str) -> (u8, u8, u8) {
    match fate {
        "seen again" => (120, 220, 120),
        "not confirmed" => (240, 190, 80),
        "known" => (110, 160, 240),
        "chance" => (150, 150, 160),
        "fault" => (220, 110, 100),
        "open" => (240, 200, 90),
        _ => (200, 200, 200),
    }
}

fn kind_rgb(kind: &str) -> (u8, u8, u8) {
    match kind {
        "transit" => (150, 200, 255),
        "single" => (230, 160, 230),
        "odd" => (200, 200, 140),
        // A kind of candidate from another kind of data gets a colour of its own.
        k => [(140, 220, 200), (240, 170, 120), (180, 170, 250), (230, 210, 120)]
            [k.bytes().map(usize::from).sum::<usize>() % 4],
    }
}

struct Dataset {
    name: String,
    title: String,
    card: String,
    trust: Value,
    run: Value,
    ledger: Vec<Value>,
    verdicts: Value,
}

struct App {
    sets: Vec<Dataset>,
    set: usize,
    view: usize,
    sel: usize,
    top: usize,
    status: Option<(String, (u8, u8, u8))>,
    /// The picture painter, when the terminal shows real pixels.
    pixels: Option<glow::Display>,
    pixels_tried: bool,
    /// What the pictures on screen show, so a key that changes nothing
    /// sends nothing.
    shown: Option<String>,
    /// The series the current candidate's pictures draw: "dataset/id", then
    /// each series by name.
    series: Option<(String, Vec<(String, Option<Series>)>)>,
}

/// One series as the search step saved it in series/: a value every `step`
/// from `start`, null where there is none.
struct Series {
    start: f64,
    step: f64,
    y: Vec<Option<f64>>,
}

impl Series {
    fn read(path: &Path) -> Option<Series> {
        let v = read_json(path);
        Some(Series {
            start: f(&v, "start")?,
            step: f(&v, "step")?,
            y: v.get("y")?.as_array()?.iter().map(Value::as_f64).collect(),
        })
    }

    fn end(&self) -> f64 {
        self.start + self.step * self.y.len().saturating_sub(1) as f64
    }

    fn points(&self) -> impl Iterator<Item = (f64, f64)> + '_ {
        self.y
            .iter()
            .enumerate()
            .filter_map(|(i, v)| v.map(|v| (self.start + i as f64 * self.step, v)))
    }
}

/// Where a picture goes on screen, and which of the candidate's panels it shows.
struct Block {
    x: u16,
    y: u16,
    cols: u16,
    rows: u16,
    panel: usize,
}

fn home() -> PathBuf {
    if let Ok(h) = std::env::var("FINDINGS_HOME") {
        return PathBuf::from(h);
    }
    PathBuf::from(std::env::var("HOME").unwrap_or_default()).join(".findings")
}

/// Plain text cut into lines of at most `w` characters, at spaces.
fn wrap(text: &str, w: usize) -> Vec<String> {
    let mut out = Vec::new();
    for para in text.lines() {
        let mut line = String::new();
        for word in para.split_whitespace() {
            if !line.is_empty() && line.chars().count() + 1 + word.chars().count() > w.max(10) {
                out.push(std::mem::take(&mut line));
            }
            if !line.is_empty() {
                line.push(' ');
            }
            line.push_str(word);
        }
        out.push(line);
    }
    out
}

fn read_json(p: &Path) -> Value {
    std::fs::read_to_string(p)
        .ok()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or(Value::Null)
}

fn load() -> Vec<Dataset> {
    let mut out = Vec::new();
    let Ok(dir) = std::fs::read_dir(home()) else { return out };
    for e in dir.flatten() {
        let d = e.path();
        if !d.join("card.yaml").exists() {
            continue;
        }
        let card = std::fs::read_to_string(d.join("card.yaml")).unwrap_or_default();
        let title = card
            .lines()
            .find_map(|l| l.strip_prefix("title:"))
            .map(|t| t.trim().to_string())
            .unwrap_or_default();
        let ledger = std::fs::read_to_string(d.join("ledger.jsonl"))
            .unwrap_or_default()
            .lines()
            .filter_map(|l| serde_json::from_str(l).ok())
            .collect();
        out.push(Dataset {
            name: e.file_name().to_string_lossy().into_owned(),
            title,
            card,
            trust: read_json(&d.join("trust.json")),
            run: read_json(&d.join("run.json")),
            ledger,
            verdicts: read_json(&d.join("verdicts.json")),
        });
    }
    out.sort_by(|a, b| a.name.cmp(&b.name));
    out
}

fn s<'a>(v: &'a Value, k: &str) -> &'a str {
    v.get(k).and_then(Value::as_str).unwrap_or("")
}

fn f(v: &Value, k: &str) -> Option<f64> {
    v.get(k).and_then(Value::as_f64)
}

fn in_view(c: &Value, view: usize) -> bool {
    let fate = s(c, "fate");
    match VIEWS[view] {
        "open" => fate == "seen again" || fate == "not confirmed",
        "all" => true,
        v => fate == v,
    }
}

impl App {
    fn ds(&self) -> Option<&Dataset> {
        self.sets.get(self.set)
    }

    fn list(&self) -> Vec<&Value> {
        self.ds()
            .map(|d| d.ledger.iter().filter(|c| in_view(c, self.view)).collect())
            .unwrap_or_default()
    }

    fn cur(&self) -> Option<&Value> {
        self.list().get(self.sel).copied()
    }

    fn count(&self, view: usize) -> usize {
        self.ds()
            .map(|d| d.ledger.iter().filter(|c| in_view(c, view)).count())
            .unwrap_or(0)
    }

    fn step(&mut self, by: isize) {
        let n = self.list().len();
        if n == 0 {
            return;
        }
        self.sel = (self.sel as isize + by).clamp(0, n as isize - 1) as usize;
    }

    fn say(&mut self, msg: &str, rgb: (u8, u8, u8)) {
        self.status = Some((msg.to_string(), rgb));
    }
}

fn main() {
    let mut args = std::env::args().skip(1);
    if let Some(a) = args.next() {
        match a.as_str() {
            "-v" | "--version" => println!("findings {VERSION}"),
            _ => {
                println!("findings: what a search found in public raw data (Fe2O3 suite)");
                println!();
                println!("Usage: findings");
                println!();
                println!("Reads ~/.findings/<dataset>/ (or $FINDINGS_HOME): the ledger of");
                println!("candidates, how each one died or lived, and how many known findings");
                println!("the search found again. The search step itself is run.py in the");
                println!("repo; it runs on a server or a plugged-in laptop, never on battery.");
            }
        }
        return;
    }

    let mut app = App {
        sets: load(),
        set: 0,
        view: 0,
        sel: 0,
        top: 0,
        status: None,
        pixels: None,
        pixels_tried: false,
        shown: None,
        series: None,
    };
    // Start on the open candidates, or on everything when none is open.
    if app.count(0) == 0 {
        app.view = VIEWS.len() - 1;
    }

    Crust::init();
    Crust::set_app_identity("findings");
    Crust::clear_screen();
    let (_, rows) = Crust::terminal_size();
    let mut footer = Pane::new(1, rows, 1, 1, 250, 236);
    footer.scroll = false;
    draw(&mut app, &mut footer);

    loop {
        let Some(key) = Input::getchr(None) else { continue };
        let page = (Crust::terminal_size().1.saturating_sub(4)) as isize;
        match key.as_str() {
            "q" | "Q" | "ESC" => {
                hide(&mut app);
                break;
            }
            "UP" => app.step(-1),
            "DOWN" => app.step(1),
            "PgUP" => app.step(-page),
            "PgDOWN" => app.step(page),
            "HOME" => app.sel = 0,
            "END" => app.step(isize::MAX / 2),
            "RIGHT" | "LEFT" => {
                let n = VIEWS.len();
                app.view = if key == "RIGHT" { (app.view + 1) % n } else { (app.view + n - 1) % n };
                (app.sel, app.top) = (0, 0);
            }
            "TAB" | "S-TAB" if app.sets.len() > 1 => {
                let n = app.sets.len();
                app.set = if key == "TAB" { (app.set + 1) % n } else { (app.set + n - 1) % n };
                (app.sel, app.top) = (0, 0);
            }
            "c" => {
                hide(&mut app);
                if let Some(d) = app.ds() {
                    popup(&format!("{}\n\n{}", style::bold(&d.name), d.card));
                }
                Crust::clear_screen();
            }
            "t" => {
                hide(&mut app);
                if let Some(d) = app.ds() {
                    popup(&trust_text(d));
                }
                Crust::clear_screen();
            }
            "R" => {
                hide(&mut app);
                app.series = None;
                let (set, view, sel) = (app.set, app.view, app.sel);
                app.sets = load();
                app.set = set.min(app.sets.len().saturating_sub(1));
                app.view = view;
                app.sel = sel;
                app.step(0);
                app.say("read again", (140, 220, 140));
                Crust::clear_screen();
            }
            // Ctrl+A, as in every Fe2O3 app: a full Claude session about
            // what is on screen.
            "C-A" => {
                hide(&mut app);
                let ctx = claude_context(&app);
                if !crust::claude_session(
                    "findings",
                    "I am in findings, my app that looks for what nobody reported in public raw data.",
                    &ctx,
                ) {
                    app.say("claude is not on the PATH", ERR_RGB);
                }
                Crust::clear_screen();
            }
            "?" => {
                hide(&mut app);
                popup(&help_text());
                Crust::clear_screen();
            }
            "r" | "C-L" | "RESIZE" => {
                hide(&mut app);
                Crust::clear_screen();
            }
            _ => {}
        }
        draw(&mut app, &mut footer);
    }

    Crust::cleanup();
    Crust::clear_screen();
}

/// Take the pictures down: before a popup, which they would cover, and
/// before the screen is cleared. The next draw puts them back.
fn hide(app: &mut App) {
    if let Some(d) = app.pixels.as_mut() {
        d.clear_all();
    }
    app.shown = None;
}

fn popup(text: &str) {
    let (cols, rows) = Crust::terminal_size();
    let mut p = Popup::centered(cols.saturating_sub(8).min(96), rows.saturating_sub(4).min(40), 252, 234);
    p.view(&crust::key_help(text));
}

fn draw(app: &mut App, footer: &mut Pane) {
    let (cols, rows) = Crust::terminal_size();
    if cols != footer.w || rows != footer.y {
        footer.w = cols;
        footer.y = rows;
        footer.full_refresh();
        hide(app);
        Crust::clear_screen();
    }
    if !app.pixels_tried {
        app.pixels_tried = true;
        let d = glow::Display::new();
        if d.real_pixels() {
            app.pixels = Some(d);
        }
    }
    if app.pixels.is_some() {
        load_series(app);
    }
    let mut out = String::new();
    let mut blocks = Vec::new();
    header(app, cols, &mut out);
    tabs(app, cols, &mut out);
    if app.sets.is_empty() {
        out.push_str(&format!(
            "{}{}",
            Cursor::at(3, 4),
            style::dim("Nothing searched yet. Run the search step from the repo: uv run run.py <dataset>")
        ));
    } else {
        list(app, cols, rows, &mut out);
        blocks = detail(app, cols, rows, &mut out);
    }
    print!("{out}");
    let help = if let Some((msg, rgb)) = app.status.take() {
        style::rgb(&format!(" {msg}"), Some(rgb), None, "")
    } else {
        style::dim(&crust::key_help(
            "↑↓ move · ←→ view · Tab dataset · c card · t trust · R read again · ^A claude · ? help · q",
        ))
        .to_string()
    };
    footer.say(&crust::with_version(&help, footer.w as usize, "findings", VERSION));
    print!("{}", Cursor::hide_seq());
    std::io::stdout().flush().ok();
    show_pictures(app, &blocks);
}

/// Read the series the current candidate's pictures draw, when it changes.
fn load_series(app: &mut App) {
    let (Some(c), Some(name)) = (app.cur(), app.ds().map(|d| d.name.clone())) else {
        app.series = None;
        return;
    };
    let key = format!("{name}/{}", s(c, "id"));
    if app.series.as_ref().is_some_and(|x| x.0 == key) {
        return;
    }
    let mut names: Vec<String> = panels(c).iter().map(|p| s(p, "series").to_string()).collect();
    names.dedup();
    let dir = home().join(&name).join("series");
    let got = names.into_iter().map(|n| (n.clone(), Series::read(&dir.join(format!("{n}.json"))))).collect();
    app.series = Some((key, got));
}

fn panels(c: &Value) -> &[Value] {
    c.get("panels").and_then(Value::as_array).map(Vec::as_slice).unwrap_or(&[])
}

fn series_of<'a>(app: &'a App, p: &Value) -> Option<&'a Series> {
    let name = s(p, "series");
    app.series.as_ref()?.1.iter().find(|x| x.0 == name)?.1.as_ref()
}

/// Paint the pictures `detail` made room for, unless they are on screen already.
fn show_pictures(app: &mut App, blocks: &[Block]) {
    if blocks.is_empty() {
        if app.shown.is_some() {
            hide(app);
        }
        return;
    }
    let Some(c) = app.cur().cloned() else { return };
    let places: Vec<String> = blocks.iter().map(|b| format!("{},{},{},{}", b.x, b.y, b.cols, b.rows)).collect();
    let key = format!("{}:{}:{}", app.ds().map(|d| d.name.as_str()).unwrap_or(""), s(&c, "id"), places.join(";"));
    if app.shown.as_deref() == Some(key.as_str()) {
        return;
    }
    let rgb = fate_rgb(s(&c, "fate"));
    let mut canvases = Vec::new();
    for b in blocks {
        let mut cv = glow::Canvas::new(b.cols, b.rows);
        cv.see_through();
        if let Some(p) = panels(&c).get(b.panel) {
            if let Some(sr) = series_of(app, p) {
                paint_panel(&mut cv, sr, p, rgb);
            }
        }
        canvases.push((cv, b.x, b.y));
    }
    let refs: Vec<(&glow::Canvas, u16, u16)> = canvases.iter().map(|(cv, x, y)| (cv, *x, *y)).collect();
    if let Some(d) = app.pixels.as_mut() {
        d.swap_canvases(&refs);
    }
    app.shown = Some(key);
}

const POINT: (u8, u8, u8) = (140, 165, 205);
const GRID: (u8, u8, u8) = (120, 120, 130);
const BOX: (u8, u8, u8) = (235, 235, 235);

/// The range to draw, low to high: the values without their most extreme
/// points, but always wide enough for the panel's `reach` (the candidate itself).
fn span_of(vals: &mut [f64], reach: (f64, f64)) -> (f64, f64) {
    if vals.is_empty() {
        return (reach.0, reach.1);
    }
    vals.sort_by(f64::total_cmp);
    let q = |p: f64| vals[((vals.len() - 1) as f64 * p).round() as usize];
    let lo = q(0.002).min(reach.0);
    let hi = q(0.998).max(reach.1);
    let pad = (hi - lo) * 0.06;
    (lo - pad, hi + pad)
}

fn pairs(v: Option<&Value>) -> Vec<(f64, f64)> {
    v.and_then(Value::as_array)
        .map(|a| {
            a.iter()
                .filter_map(|p| Some((p.get(0)?.as_f64()?, p.get(1)?.as_f64()?)))
                .collect()
        })
        .unwrap_or_default()
}

/// A panel's points and its x range: the whole series, or, with "fold",
/// every point within `half` of the candidate, folded at its period.
fn panel_points(sr: &Series, p: &Value) -> (Vec<(f64, f64)>, f64, f64) {
    match p.get("fold").filter(|v| v.is_object()) {
        Some(fd) => {
            let (at, half) = (f(fd, "at").unwrap_or(0.0), f(fd, "half").unwrap_or(1.0));
            let every = f(fd, "every").filter(|e| *e > 0.0);
            let phase = |t: f64| match every {
                Some(e) => (t - at + 0.5 * e).rem_euclid(e) - 0.5 * e,
                None => t - at,
            };
            let pts = sr.points().map(|(t, v)| (phase(t), v)).filter(|(x, _)| x.abs() <= half).collect();
            (pts, -half, half)
        }
        None => (sr.points().collect(), sr.start, sr.end()),
    }
}

fn reach_of(p: &Value) -> (f64, f64) {
    let r = p.get("reach").and_then(Value::as_array);
    let at = |i: usize, d: f64| r.and_then(|r| r.get(i)).and_then(Value::as_f64).unwrap_or(d);
    (at(0, -1.0), at(1, 1.0))
}

fn dot_at(cv: &mut glow::Canvas, x: f64, y: f64, size: i64, rgb: (u8, u8, u8), a: f64) {
    let (x0, y0) = (x.round() as i64 - size / 2, y.round() as i64 - size / 2);
    for dy in 0..size {
        for dx in 0..size {
            cv.blend(x0 + dx, y0 + dy, rgb, a);
        }
    }
}

/// One panel, as the search step described it: every point, the zero line,
/// a tick every `ticks`, the `marks` tinted with their points joined in the
/// candidate's colour, the fitted `shape` and the average `line`.
fn paint_panel(cv: &mut glow::Canvas, sr: &Series, p: &Value, rgb: (u8, u8, u8)) {
    let (pts, x0, x1) = panel_points(sr, p);
    let fold = p.get("fold").is_some_and(Value::is_object);
    let mut vals: Vec<f64> = pts.iter().map(|q| q.1).collect();
    let (lo, hi) = span_of(&mut vals, reach_of(p));
    let (w, h) = (cv.w as f64, cv.h as f64);
    let xt = |t: f64| (t - x0) / (x1 - x0).max(1e-9) * (w - 1.0);
    let yv = |v: f64| (hi - v) / (hi - lo) * (h - 1.0);
    let dot = (cv.cell_h() / if fold { 8.0 } else { 10.0 }).clamp(1.0, 3.0) as i64;
    cv.line((0.0, yv(0.0)), (w - 1.0, yv(0.0)), 1.0, GRID, 0.45);
    if let Some(step) = f(p, "ticks").filter(|t| *t > 0.0) {
        let mut at = step;
        while x0 + at < x1 {
            let x = xt(x0 + at);
            cv.line((x, h - 1.0 - cv.cell_h() * 0.35), (x, h - 1.0), 1.0, GRID, 0.8);
            at += step;
        }
    }
    let marks = pairs(p.get("marks"));
    for (a, b) in &marks {
        let (a, b) = (xt(*a), xt(*b).max(xt(*a) + 2.0));
        for x in a.floor() as i64..=b.ceil() as i64 {
            for y in 0..cv.h as i64 {
                cv.blend(x, y, rgb, 0.10);
            }
        }
    }
    // Points in a mark are joined, so each dip reads as one stroke.
    let mut prev: Option<(f64, f64, bool)> = None;
    for &(t, v) in &pts {
        let inside = marks.iter().any(|(a, b)| t > *a && t < *b);
        if let Some((pt, pv, pin)) = prev {
            if !fold && (inside || pin) && t - pt < 1.5 * sr.step {
                cv.line((xt(pt), yv(pv)), (xt(t), yv(v)), dot as f64, rgb, 0.9);
            }
        }
        dot_at(cv, xt(t), yv(v), dot, if inside { rgb } else { POINT }, if fold { 0.7 } else { 0.9 });
        prev = Some((t, v, inside));
    }
    for pair in pairs(p.get("shape")).windows(2) {
        cv.line((xt(pair[0].0), yv(pair[0].1)), (xt(pair[1].0), yv(pair[1].1)), 1.0, BOX, 0.6);
    }
    // The average, evenly over the panel. Empty steps are stepped over, not
    // drawn as breaks: a short dip has steps narrower than its points.
    if let Some(line) = p.get("line").and_then(Value::as_array).filter(|l| !l.is_empty()) {
        let n = line.len() as f64;
        let thick = (cv.cell_h() / 7.0).clamp(1.5, 3.5);
        let mut last = None;
        for (i, v) in line.iter().enumerate() {
            let Some(v) = v.as_f64() else { continue };
            let pt = (xt(x0 + (i as f64 + 0.5) * (x1 - x0) / n), yv(v));
            if let Some(l) = last {
                cv.line(l, pt, thick, rgb, 1.0);
            }
            last = Some(pt);
        }
    }
}

fn header(app: &App, cols: u16, out: &mut String) {
    const BAR: (u8, u8, u8) = (38, 38, 38);
    let bg = style::set_bg_rgb(BAR.0, BAR.1, BAR.2);
    let armed = |t: &str| t.replace(style::RESET, &format!("{}{}", style::RESET, bg));
    let (name, title, right) = match app.ds() {
        Some(d) => (d.name.clone(), d.title.clone(), trust_line(d)),
        None => (String::new(), String::new(), String::new()),
    };
    let left = format!(
        " {}  {}  {} ",
        style::rgb("findings", Some(RUST_RGB), None, "b"),
        style::rgb(&name, Some((255, 220, 140)), None, "b"),
        style::dim(&title)
    );
    let pad = (cols as usize).saturating_sub(crust::display_width(&left) + crust::display_width(&right));
    let line = format!("{bg}{}{}{}", armed(&left), " ".repeat(pad.max(1)), armed(&right));
    out.push_str(&format!(
        "{}{}{}{}",
        Cursor::at(1, 1),
        crust::truncate_ansi(&line, cols as usize),
        style::RESET,
        seq::ERASE_EOL
    ));
}

/// "found again 61% (123 of 201)", or how far a running search has come.
fn trust_line(d: &Dataset) -> String {
    let t = &d.trust;
    let mut parts = Vec::new();
    if let (Some(done), Some(of)) = (f(&d.run, "done"), f(&d.run, "of")) {
        if done < of {
            parts.push(style::rgb(&format!("searching {done:.0} of {of:.0}"), Some((240, 190, 80)), None, ""));
        }
    }
    if let (Some(found), Some(all)) = (f(t, "found_again"), f(t, "findable")) {
        let share = if all > 0.0 { format!("{:.0}%", 100.0 * found / all) } else { "—".into() };
        let rgb = if all > 0.0 && found / all >= 0.5 { (120, 220, 120) } else { (240, 190, 80) };
        parts.push(format!(
            "found again {} ({found:.0} of {all:.0} findable)",
            style::rgb(&share, Some(rgb), None, "b")
        ));
        if let Some(n) = f(t, "slices") {
            let word = Some(s(t, "word")).filter(|w| !w.is_empty()).unwrap_or("slice");
            parts.push(format!("{n:.0} {word}s"));
        }
    } else if parts.is_empty() {
        parts.push("not judged yet".into());
    }
    format!("{} ", parts.join("  ·  "))
}

fn tabs(app: &App, cols: u16, out: &mut String) {
    let mut line = String::from(" ");
    for (i, v) in VIEWS.iter().enumerate() {
        let label = format!(" {v} {} ", app.count(i));
        let rgb = fate_rgb(v);
        line.push_str(&if i == app.view {
            style::rgb(&label, Some((20, 20, 20)), Some(rgb), "b")
        } else {
            style::rgb(&label, Some(rgb), None, "")
        });
        line.push(' ');
    }
    out.push_str(&format!(
        "{}{}{}",
        Cursor::at(1, 2),
        crust::truncate_ansi(&line, cols as usize),
        seq::ERASE_EOL
    ));
}

fn list(app: &mut App, cols: u16, rows: u16, out: &mut String) {
    let w = LIST_W.min(cols / 2) as usize;
    let h = rows.saturating_sub(3) as usize;
    let n = app.list().len();
    if app.sel < app.top {
        app.top = app.sel;
    } else if app.sel >= app.top + h {
        app.top = app.sel + 1 - h;
    }
    let items = app.list();
    for row in 0..h {
        let i = app.top + row;
        let line = match items.get(i) {
            Some(c) => {
                let what = match s(c, "label") {
                    "" => s(c, "kind"),
                    l => l,
                };
                let text = format!(" {:<16} {:<10} {:>7}", s(c, "id"), what, format!("{:.1}", f(c, "snr").unwrap_or(0.0)));
                let text: String = text.chars().take(w.saturating_sub(3)).collect();
                let dot = style::rgb("●", Some(fate_rgb(s(c, "fate"))), None, "");
                let body = if i == app.sel {
                    style::rgb(&format!("{text:<width$}", width = w - 3), Some((20, 20, 20)), Some(kind_rgb(s(c, "kind"))), "")
                } else {
                    style::rgb(&text, Some(kind_rgb(s(c, "kind"))), None, "")
                };
                format!(" {dot}{body}")
            }
            None if i == 0 && n == 0 => style::dim("  nothing here"),
            None => String::new(),
        };
        out.push_str(&format!("{}{}{}", Cursor::at(1, (row + 3) as u16), crust::truncate_ansi(&line, w), seq::ERASE_EOL));
    }
}

fn detail(app: &App, cols: u16, rows: u16, out: &mut String) -> Vec<Block> {
    let x = LIST_W.min(cols / 2) + 2;
    let w = cols.saturating_sub(x + 1) as usize;
    let h = rows.saturating_sub(3) as usize;
    let mut lines: Vec<String> = Vec::new();
    let mut blocks = Vec::new();
    match app.cur() {
        None => lines.push(style::dim("No candidate in this view.")),
        Some(c) => {
            let fate = s(c, "fate");
            lines.push(format!(
                "{}  {}",
                style::rgb(s(c, "id"), Some(kind_rgb(s(c, "kind"))), None, "b"),
                style::rgb(fate, Some(fate_rgb(fate)), None, "b")
            ));
            if !s(c, "why").is_empty() {
                lines.push(style::rgb(s(c, "why"), Some(fate_rgb(fate)), None, ""));
            }
            lines.push(String::new());
            lines.extend(numbers(c));
            lines.push(String::new());
            // The tests in the order they ran: cheapest kill first.
            for k in ["fault", "known", "chance", "second", "outlier", "papers"] {
                if let Some(v) = c.get("tests").and_then(|t| t.get(k)).and_then(Value::as_str) {
                    lines.push(format!("{} {v}", style::dim(&format!("{k:<8}"))));
                }
            }
            let verdict = app.sets.get(app.set).and_then(|d| d.verdicts.get(s(c, "id")));
            if let Some(v) = verdict.and_then(|v| v.get("text")).and_then(Value::as_str) {
                lines.push(String::new());
                for (i, l) in wrap(v, w.saturating_sub(10)).into_iter().enumerate() {
                    let label = if i == 0 { "claude" } else { "" };
                    lines.push(format!("{} {l}", style::dim(&format!("{label:<8}"))));
                }
            }
            lines.push(String::new());
            let plan = picture_plan(app, c, h.saturating_sub(lines.len() + 2));
            if !plan.is_empty() {
                for (panel, n, caption) in plan {
                    lines.push(caption);
                    let y = (lines.len() + 3) as u16;
                    blocks.push(Block { x, y, cols: w.saturating_sub(1) as u16, rows: n as u16, panel });
                    lines.extend(std::iter::repeat_n(String::new(), n));
                }
            } else {
                let ph = (rows as usize).saturating_sub(lines.len() + 8).clamp(4, 10);
                let sketch = c.get("sketch");
                match sketch.and_then(|k| k.get("y")).and_then(Value::as_array) {
                    Some(y) if !y.is_empty() => {
                        let sk = sketch.unwrap_or(&Value::Null);
                        lines.push(style::dim(s(sk, "title")));
                        lines.extend(draw_sketch(y, w.saturating_sub(2).min(64), ph, fate_rgb(fate)));
                        lines.push(style::dim(s(sk, "note")));
                    }
                    _ => lines.push(style::dim("No picture to draw.")),
                }
            }
            lines.push(String::new());
            lines.push(style::dim(&format!("Show it again: {}", s(c, "show"))));
        }
    }
    for row in 0..h {
        let line = lines.get(row).map(String::as_str).unwrap_or("");
        out.push_str(&format!("{}{}{}", Cursor::at(x, (row + 3) as u16), crust::truncate_ansi(line, w), seq::ERASE_EOL));
    }
    blocks
}

/// The pictures that fit in `avail` rows, each with its caption: the
/// candidate's panels whose series could be read. Close-ups (a "fold") take
/// what the others leave. Empty when the terminal shows no pixels or there
/// is too little room.
fn picture_plan(app: &App, c: &Value, avail: usize) -> Vec<(usize, usize, String)> {
    if app.pixels.is_none() {
        return Vec::new();
    }
    let rgb = fate_rgb(s(c, "fate"));
    let ready: Vec<(usize, &Value, &Series)> = panels(c)
        .iter()
        .enumerate()
        .filter_map(|(i, p)| series_of(app, p).map(|sr| (i, p, sr)))
        .collect();
    let n = ready.len();
    let rest = avail.saturating_sub(n);
    if n == 0 || rest < 4 * n {
        return Vec::new();
    }
    let close = |p: &Value| p.get("fold").is_some_and(Value::is_object);
    let wide = if n == 1 {
        rest.min(16)
    } else if n >= 3 {
        (rest / 3).clamp(3, 8)
    } else {
        (rest * 2 / 5).clamp(4, 10)
    };
    let used = wide * ready.iter().filter(|(_, p, _)| !close(p)).count();
    // Two close-ups, such as ten days around a dip and the dip itself, share what is left.
    let closes = ready.iter().filter(|(_, p, _)| close(p)).count().max(1);
    let mut plan = Vec::new();
    for (i, p, sr) in ready {
        let mut caption = String::new();
        if let Some(parts) = p.get("caption").and_then(Value::as_array) {
            for part in parts {
                let text = part.get(0).and_then(Value::as_str).unwrap_or("");
                caption += &if part.get(1).and_then(Value::as_bool).unwrap_or(false) {
                    style::rgb(text, Some(rgb), None, "")
                } else {
                    style::dim(text)
                };
            }
        }
        if !s(p, "unit").is_empty() {
            let (pts, _, _) = panel_points(sr, p);
            let mut vals: Vec<f64> = pts.iter().map(|q| q.1).collect();
            let (lo, hi) = span_of(&mut vals, reach_of(p));
            caption += &style::dim(&format!(" · +{} to −{} {}", fmt(hi), fmt(-lo), s(p, "unit")));
        }
        let rows = if close(p) && n > 1 { (rest.saturating_sub(used) / closes).min(14) } else { wide };
        plan.push((i, rows, caption));
    }
    plan
}

fn numbers(c: &Value) -> Vec<String> {
    let a: Vec<&str> = c
        .get("numbers")
        .and_then(Value::as_array)
        .map(|v| v.iter().filter_map(Value::as_str).collect())
        .unwrap_or_default();
    let mut b = vec![format!("signal {:.1}", f(c, "snr").unwrap_or(0.0))];
    if let Some(st) = f(c, "strength").filter(|x| *x > 0.0) {
        b.push(format!("strength {st:.2}"));
    }
    b.push(format!("{} in {}", s(c, "kind"), s(c, "where")));
    vec![a.join(" · "), b.join(" · ")]
}

/// A short run of values as braille dots, higher values higher up.
fn draw_sketch(curve: &[Value], w: usize, h: usize, rgb: (u8, u8, u8)) -> Vec<String> {
    let vals: Vec<Option<f64>> = curve.iter().map(Value::as_f64).collect();
    let got: Vec<f64> = vals.iter().flatten().copied().collect();
    if got.is_empty() || w < 4 {
        return vec![style::dim("No picture to draw.")];
    }
    let lo = got.iter().copied().fold(f64::INFINITY, f64::min);
    let hi = got.iter().copied().fold(f64::NEG_INFINITY, f64::max);
    let span = (hi - lo).max(1e-9);
    let mut c = plot::canvas::BrailleCanvas::new(w, h);
    let (pw, ph) = (c.px_width(), c.px_height());
    let color = Some(rgb_to_256(rgb));
    let n = vals.len().max(2);
    let row = |v: f64| ((hi - v) / span) * (ph - 1) as f64;
    let mut last: Option<(usize, f64)> = None;
    for (i, v) in vals.iter().enumerate() {
        let Some(v) = v else {
            last = None;
            continue;
        };
        let x = i * (pw - 1) / (n - 1);
        let (x0, y0) = last.unwrap_or((x, row(*v)));
        // A line from the last point, one dot column at a time.
        for xx in x0..=x {
            let t = if x > x0 { (xx - x0) as f64 / (x - x0) as f64 } else { 1.0 };
            let y = y0 + (row(*v) - y0) * t;
            let prev = if xx > x0 { y0 + (row(*v) - y0) * ((xx - 1 - x0) as f64 / (x - x0).max(1) as f64) } else { y };
            for yy in prev.min(y).round() as usize..=prev.max(y).round() as usize {
                c.set_dot(xx, yy, color);
            }
        }
        last = Some((x, row(*v)));
    }
    c.render().lines().map(String::from).collect()
}

fn rgb_to_256((r, g, b): (u8, u8, u8)) -> u8 {
    let q = |v: u8| ((v as u16 * 5 + 127) / 255) as u8;
    16 + 36 * q(r) + 6 * q(g) + q(b)
}

fn fmt(v: f64) -> String {
    let a = v.abs();
    if a >= 1000.0 {
        format!("{v:.0}")
    } else if a >= 100.0 {
        format!("{v:.1}")
    } else if a >= 10.0 {
        format!("{v:.2}")
    } else {
        format!("{v:.4}")
    }
}

fn trust_text(d: &Dataset) -> String {
    let t = &d.trust;
    if t.is_null() {
        return format!("{}\n\nNot judged yet.", style::bold(&d.name));
    }
    let mut o = format!("{}  {}\n\n", style::bold(&d.name), style::dim(&d.title));
    o.push_str("The search never saw the known findings. Of those it could have\nfound, it found again");
    match s(t, "groups_by") {
        "" => o.push_str(":\n\n"),
        by => o.push_str(&format!(", split by {by}:\n\n")),
    }
    if let Some(rows) = t.get("groups").and_then(Value::as_array) {
        for r in rows {
            let r = r.as_array().cloned().unwrap_or_default();
            let label = r.first().and_then(Value::as_str).unwrap_or("");
            let got = r.get(1).and_then(Value::as_f64).unwrap_or(0.0);
            let all = r.get(2).and_then(Value::as_f64).unwrap_or(0.0);
            let share = if all > 0.0 { format!("{:.0}%", 100.0 * got / all) } else { "—".into() };
            o.push_str(&format!("  {label:<18} {got:>4.0} of {all:<4.0} {share}\n"));
        }
    }
    o.push_str(&format!(
        "  {:<18} {:>4.0} of {:<4.0}\n\n",
        "all",
        f(t, "found_again").unwrap_or(0.0),
        f(t, "findable").unwrap_or(0.0)
    ));
    if let Some(n) = f(t, "too_faint").filter(|n| *n > 0.0) {
        o.push_str(&format!("{n:.0} more known findings are too weak in this data to beat chance.\n\n"));
    }
    if let Some(c) = t.get("chance").and_then(Value::as_object) {
        o.push_str(&format!("Chance alone, from the {}, reaches a signal of\n", s(t, "chance_from")));
        let names = t.get("chance_names");
        for (k, v) in c {
            let name = names.and_then(|n| n.get(k)).and_then(Value::as_str).unwrap_or(k);
            o.push_str(&format!("  {:.1} for {name}\n", v.as_f64().unwrap_or(0.0)));
        }
        o.push('\n');
    }
    if let Some(p) = t.get("papers").filter(|p| p.is_object()) {
        let pair = |k: &str| {
            let a = p.get(k).and_then(Value::as_array);
            let n = |i: usize| a.and_then(|a| a.get(i)).and_then(Value::as_f64).unwrap_or(0.0);
            (n(0), n(1))
        };
        let ((kf, kn), (mf, mn)) = (pair("known"), pair("made_up"));
        o.push_str(&format!(
            "The paper check found the paper for {kf:.0} of {kn:.0} known findings,\n\
             and called {mf:.0} of {mn:.0} made-up ones new.\n\n"
        ));
    }
    if let Some(fates) = t.get("fates") {
        o.push_str("Candidates by fate:\n");
        for k in ["seen again", "not confirmed", "known", "chance", "fault"] {
            o.push_str(&format!(
                "  {} {}\n",
                style::rgb(&format!("{k:<14}"), Some(fate_rgb(k)), None, ""),
                f(fates, k).unwrap_or(0.0)
            ));
        }
    }
    o.push_str(&format!(
        "\n{} {}s searched, {} with no data. Judged {}.",
        f(t, "slices").unwrap_or(0.0),
        Some(s(t, "word")).filter(|w| !w.is_empty()).unwrap_or("slice"),
        f(t, "missing").unwrap_or(0.0),
        s(t, "judged").get(..16).unwrap_or("").replace('T', " ") + " UTC"
    ));
    o
}

fn help_text() -> String {
    format!(
        "{}\n\n  \
         A search looked through public raw data for things nobody reported.\n  \
         Each candidate met three kills, cheapest first: a fault in the\n  \
         instrument, a known finding, or chance. The few left get a second\n  \
         look, and Claude reads the papers on each to see if one reports it.\n  \
         What is left waits here for an expert.\n\n  \
         VIEWS (← →)\n    \
           open      alive: seen again, or not confirmed yet\n    \
           known     explained by a known finding\n    \
           chance    no stronger than what pure noise gives\n    \
           fault     a fault in the instrument, not in what it measured\n    \
           all       everything\n\n  \
         KEYS\n    \
           ↑ ↓ PgUp PgDn   move\n    \
           Tab             the next dataset\n    \
           c               the dataset's card: data, description, known findings\n    \
           t               the trust: how many known findings were found again\n    \
           R               read the files again, after a run\n    \
           Ctrl-A          a full Claude session about this candidate\n    \
           ? q             this help · quit\n\n  \
         The search step is run.py in the repo. It writes ~/.findings/.\n\n  \
         {}",
        style::rgb(&format!("findings v{VERSION}"), Some(RUST_RGB), None, "b"),
        style::dim("ESC or q closes this.")
    )
}

fn claude_context(app: &App) -> String {
    let Some(d) = app.ds() else { return "No dataset searched yet.".into() };
    let mut ctx = format!("Dataset: {} ({}).\n", d.name, d.title);
    ctx.push_str(&format!("Trust: {}\n", serde_json::to_string(&d.trust).unwrap_or_default()));
    if let Some(c) = app.cur() {
        let mut c = c.clone();
        if let Some(o) = c.as_object_mut() {
            for k in ["curve", "sketch", "panels"] {
                o.remove(k);
            }
        }
        ctx.push_str(&format!(
            "\nThe candidate on screen, as the search step wrote it:\n{}\n",
            serde_json::to_string_pretty(&c).unwrap_or_default()
        ));
    }
    ctx.push_str(&format!(
        "\nThe dataset's card:\n{}\n\nThe ledger is ~/.findings/{}/ledger.jsonl and the search code is the findings repo (run.py, hunt/).\n",
        d.card, d.name
    ));
    ctx
}
