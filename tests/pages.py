"""Pieces of application forms, to put a page together from. `try_form` in conftest.py runs it."""
import json

HEAD = """<!doctype html><title>Form</title><style>[hidden]{display:none}</style>
<script>
const $ = id => document.getElementById(id);
const post = (path, data) => fetch(path, {method: 'POST', body: JSON.stringify(data)});
const values = () => Object.fromEntries([...document.querySelectorAll('input[id],select[id],textarea[id]')]
  .map(e => [e.id, e.type === 'file' ? (e.files[0] || {}).name : e.type === 'checkbox' ? e.checked : e.value]));
const done = () => { document.body.innerHTML = '<h1>Thank you for applying</h1>'; };
let send = async () => { await post('/submitted', values()); done(); };
</script>"""
NAME = """<div class="field"><label for="first_name">First Name*</label><input id="first_name"></div>"""
RESUME = """<div class="field" role="group" aria-labelledby="rl" id="rbox"><div id="rl">Resume/CV*</div><input type="file" id="resume"></div>
<script>$('resume').onchange = e => { const s = document.createElement('p'); s.textContent = e.target.files[0].name; $('rbox').after(s); }</script>"""
BUTTON = """<button type="button" id="go" onclick="send()">Submit application</button>"""


def field(label, control):
    return f'<div class="field"><label for="{control.split(chr(34))[1]}">{label}</label>{control}</div>'


SINGLE = """<div class="field"><label id="ml" for="m">Pick one*</label><div class="select__control">
<span id="one" class="select__single-value"></span><input id="m" role="combobox" aria-labelledby="ml"></div></div>
<script>let picked = '';
$('m').onclick = () => { shut(); const menu = document.createElement('div'); menu.className = 'menu';
  for (const t of %s) { const o = document.createElement('div'); o.setAttribute('role', 'option'); o.textContent = t; menu.append(o);
    o.onclick = () => { picked = t; shut(); $('one').textContent = t; }; }
  document.body.append(menu); };
const shut = () => document.querySelectorAll('.menu').forEach(m => m.remove());
document.addEventListener('keydown', e => { if (e.key === 'Escape') { clearTimeout(later); shut(); } });
send = async () => { await post('/submitted', {picked}); done(); };</script>"""
SEARCH = """<div class="field"><label for="m">Location</label><input id="m" role="combobox"></div><script>
const shut = () => document.querySelectorAll('.menu').forEach(m => m.remove());
const draw = list => { shut(); const menu = document.createElement('div'); menu.className = 'menu';
  for (const t of list) { const o = document.createElement('div'); o.setAttribute('role', 'option'); o.innerText = t;
    o.onclick = () => { $('m').value = t.split('\\n')[0]; shut(); }; menu.append(o); } document.body.append(menu); };
let later; $('m').oninput = () => { clearTimeout(later); if ($('m').value.length < 3) return;
  draw(%s); later = setTimeout(() => draw(%s), 700); };
document.addEventListener('keydown', e => { if (e.key === 'Escape') { clearTimeout(later); shut(); } });</script>"""


def lookup(label, *offered):
    """A box that offers whatever contains the typed words."""
    return (SEARCH % ("found()", "found()")).replace("Location", label).replace("), 700)", "), 100)").replace(
        "<script>", f"<script>const found = () => {json.dumps(offered)}.filter(o => o.toLowerCase().includes($('m').value.toLowerCase()));")
