// Poster play buttons (the trailer_button macro): play the YouTube trailer
// in an overlay. A button with only an IMDb id asks /trailer for it first.
(function () {
  'use strict';

  var dialog = document.createElement('dialog');
  dialog.className = 'trailer';
  dialog.innerHTML =
    '<div class="trailer-head"><h2></h2>' +
    '<button type="button" class="trailer-close" aria-label="Close trailer">✕</button></div>' +
    '<div class="trailer-frame"></div>';
  document.body.appendChild(dialog);
  var heading = dialog.querySelector('h2');
  var frame = dialog.querySelector('.trailer-frame');

  function message(text) {
    frame.innerHTML = '';
    var p = document.createElement('p');
    p.className = 'trailer-note';
    p.textContent = text;
    frame.appendChild(p);
  }

  function play(id) {
    var iframe = document.createElement('iframe');
    iframe.src = 'https://www.youtube-nocookie.com/embed/' + encodeURIComponent(id) + '?autoplay=1&rel=0';
    iframe.title = heading.textContent;
    iframe.allow = 'autoplay; encrypted-media; picture-in-picture; fullscreen';
    iframe.allowFullscreen = true;
    frame.innerHTML = '';
    frame.appendChild(iframe);
  }

  function open(btn) {
    heading.textContent = btn.dataset.title + ' — trailer';
    dialog.showModal();
    if (btn.dataset.youtube) return play(btn.dataset.youtube);
    message('Looking for the trailer…');
    fetch('/trailer?imdb=' + encodeURIComponent(btn.dataset.imdb) + '&type=' + encodeURIComponent(btn.dataset.type || 'movie'))
      .then(function (resp) { return resp.json(); })
      .then(function (data) {
        if (!dialog.open) return;
        if (data.youtube) {
          btn.dataset.youtube = data.youtube;  // the next click needs no lookup
          play(data.youtube);
        } else {
          message(data.error || 'Trakt has no trailer for this title.');
        }
      })
      .catch(function () { if (dialog.open) message('The trailer could not be loaded.'); });
  }

  // Closing removes the player, which stops the video
  dialog.addEventListener('close', function () { frame.innerHTML = ''; });
  dialog.addEventListener('click', function (e) {
    if (e.target === dialog || e.target.closest('.trailer-close')) dialog.close();
  });
  document.addEventListener('click', function (e) {
    var btn = e.target.closest('.trailer-btn');
    if (btn) open(btn);
  });
})();
