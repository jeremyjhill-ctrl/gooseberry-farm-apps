// More photos on a product (shop admin). Each one is shrunk here and uploaded on its own as soon as it's picked, so a
// listing can have a dozen phone photos without one giant, slow save. The form then just sends their names.
// With colors turned on, each photo can be tied to a color: picking that color on the shop shows that photo.
(function () {
  var pick = document.getElementById('more_pick');
  if (!pick) return;
  var form = pick.form, list = document.getElementById('more_list'), note = document.getElementById('more_note');
  var max = Number(list.dataset.max), busy = 0;

  function colorInputs() { return Array.prototype.slice.call(form.querySelectorAll('input[name=ch_name]')); }
  function colorsOn() { var c = document.getElementById('has_choices'); return !!(c && c.checked && colorInputs().some(function (i) { return i.value.trim(); })); }

  // Each photo's color menu follows the color boxes as they're typed, remembering its color by row (so renaming
  // "Green" to "Forest green" keeps its photo).
  function refresh() {
    var inputs = colorInputs(), on = colorsOn();
    form.querySelectorAll('[data-photo-color]').forEach(function (box) {
      var sel = box.querySelector('select');
      if (sel.dataset.name) {  // first time: find the saved color's row
        inputs.forEach(function (inp, n) { if (inp.value.trim() === sel.dataset.name) sel.dataset.row = n; });
        delete sel.dataset.name;
      }
      sel.textContent = '';
      sel.appendChild(new Option('Not one color', ''));
      inputs.forEach(function (inp, n) {
        var v = inp.value.trim();
        if (!v) return;
        var o = new Option(v, v); o.dataset.row = n;
        o.selected = sel.dataset.row === String(n);
        sel.appendChild(o);
      });
      box.hidden = !on;
    });
    var left = max - list.children.length;
    pick.closest('label').hidden = left <= 0;
  }
  form.addEventListener('change', function (e) {
    if (e.target.matches('[data-photo-color] select')) {
      var o = e.target.options[e.target.selectedIndex];
      if (o && o.dataset.row !== undefined) e.target.dataset.row = o.dataset.row; else delete e.target.dataset.row;
    } else refresh();
  });
  form.addEventListener('input', function (e) { if (e.target.name === 'ch_name') refresh(); });

  list.addEventListener('click', function (e) {
    var b = e.target.closest('button');
    if (!b) return;
    var item = b.closest('.more');
    if (b.dataset.act === 'remove') item.remove();
    if (b.dataset.act === 'left' && item.previousElementSibling) list.insertBefore(item, item.previousElementSibling);
    refresh();
  });

  function say(text) { note.textContent = text; note.hidden = !text; }

  function add(url) {
    var item = document.getElementById('more_item').content.firstElementChild.cloneNode(true);
    item.querySelector('img').src = url;
    item.classList.add('loading');
    list.appendChild(item);
    refresh();
    busy++;
    var data = new FormData();
    data.append('photo_data', url);
    return fetch(list.dataset.upload, { method: 'POST', body: data, credentials: 'same-origin' })
      .then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); })
      .then(function (d) { item.querySelector('input[name=mp_name]').value = d.name; item.classList.remove('loading'); })
      .catch(function () { item.remove(); refresh(); throw new Error('upload'); })
      .finally(function () { busy--; });
  }

  pick.addEventListener('change', function () {
    var files = Array.prototype.slice.call(pick.files || []), room = max - list.children.length, over = files.length > room, bad = 0;
    files = files.slice(0, Math.max(0, room));
    pick.value = '';
    if (!files.length) { if (over) say('That\'s the most photos a listing can have (' + (max + 1) + ').'); return; }
    var n = 0;
    busy++;  // the whole batch, so Save waits even between photos
    files.reduce(function (before, file) {
      return before.then(function () {
        n++;
        say('Uploading photo ' + n + ' of ' + files.length + '…');
        return new Promise(function (ok) {
          var p = new Image();
          p.onload = function () { var u = window.shrinkPhoto(p, 0); URL.revokeObjectURL(p.src); add(u).then(ok, function () { bad++; ok(); }); };
          p.onerror = function () { bad++; ok(); };
          p.src = URL.createObjectURL(file);
        });
      });
    }, Promise.resolve()).then(function () {
      busy--;
      say((bad ? bad + (bad === 1 ? " photo didn't" : " photos didn't") + ' upload. Please try again. ' : '') +
          (over ? 'Some were left out: a listing can have up to ' + (max + 1) + ' photos. ' : '') +
          (bad < files.length ? 'Press Save at the bottom to keep the new photos.' : ''));
    });
  });

  form.addEventListener('submit', function (e) {
    if (busy > 0) { e.preventDefault(); say('Photos are still uploading. Please wait a moment, then press Save.'); note.scrollIntoView({ block: 'center' }); }
  });
  refresh();
})();
