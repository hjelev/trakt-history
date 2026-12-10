// Shows an actor's photo while a link with data-photo is hovered or focused.
(function () {
  'use strict';

  var GAP = 8;
  var DELAY = 80; // ms, so sweeping across a list doesn't load every photo
  var img = document.createElement('img');
  img.className = 'actor-photo';
  img.alt = '';
  img.hidden = true;
  document.body.appendChild(img);

  var link = null;
  var timer = null;

  function hide() {
    clearTimeout(timer);
    link = null;
    img.hidden = true;
  }

  function place() {
    var box = link.getBoundingClientRect();
    img.hidden = false;
    var w = img.offsetWidth, h = img.offsetHeight;
    var below = box.bottom + GAP;
    var top = below + h <= window.innerHeight ? below : Math.max(GAP, box.top - GAP - h);
    img.style.top = top + 'px';
    img.style.left = Math.max(GAP, Math.min(box.left, document.documentElement.clientWidth - w - GAP)) + 'px';
  }

  function show(target) {
    if (target === link) return;
    hide();
    link = target;
    timer = setTimeout(function () {
      var photo = new Image();
      photo.onload = function () {
        if (link !== target) return; // moved on while it loaded
        img.src = photo.src;
        place();
      };
      photo.src = target.dataset.photo;
    }, DELAY);
  }

  function photoLink(e) {
    return e.target.closest ? e.target.closest('[data-photo]') : null;
  }

  document.addEventListener('pointerover', function (e) {
    if (e.pointerType !== 'mouse') return;
    var target = photoLink(e);
    if (target) show(target);
    else if (link) hide();
  });
  document.addEventListener('focusin', function (e) {
    var target = photoLink(e);
    if (target && target.matches(':focus-visible')) show(target);
  });
  document.addEventListener('focusout', hide);
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape') hide(); });
  document.addEventListener('scroll', hide, { passive: true, capture: true });
  window.addEventListener('pagehide', hide);
  document.documentElement.addEventListener('pointerleave', hide);
})();
