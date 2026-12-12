'use strict';

const $ = selector => document.querySelector(selector);
const all = selector => [...document.querySelectorAll(selector)];
const root = document.documentElement;
const dialog = $('dialog');
const phases = ['idle', 'listen', 'speak'];
const captions = {
  sky: [['Shh,', 'I’m asleep.'], ['Go on,', 'I’m here.'], ['Hello,', 'I’m Grom.']],
  web2000: [['GROM.EXE', 'STANDBY'], ['GROM.EXE', 'LISTENING'], ['GROM.EXE', 'SPEAKING']],
  web3010: [['On air', 'Silence'], ['On air', 'Your voice'], ['On air', 'Grom']],
};
const colors = {sky: '#75b4e7', web2000: '#0032d9', web3010: '#0a1012', compare: '#f1f0eb'};
const themes = Object.keys(captions);
const gallery = all('.comparison a');
const stateButtons = all('[data-choice]');
let current = 'sky';
let phase = root.dataset.phase;

function renderArtwork() {
  const poster = gallery[themes.indexOf(current)].querySelector('img');
  ['.artwork img', 'dialog img'].forEach(sel => {
    const img = $(sel);
    img.src = poster.src;
    img.alt = poster.alt;
  });
  const save = $('dialog a');
  save.href = poster.src;
  save.download = 'Grom-' + current + '.png';
}

function renderFace() {
  const i = phases.indexOf(phase);
  root.dataset.phase = phase;
  stateButtons.forEach((b, idx) => b.setAttribute('aria-pressed', String(idx === i)));
  $('.dial').setAttribute('aria-label', 'Switch to “' + stateButtons[(i+1)%3].textContent + '”');
  const transcript = all('.lcd text')
    .filter(node => getComputedStyle(node).display !== 'none')
    .map(node => node.textContent.trim().replace(/\s+/g, ' '));
  $('.dial').setAttribute('aria-description', transcript.join(' '));
  [$('.above').textContent, $('.below').textContent] = captions[current][i];
}

function route() {
  const dest = location.hash.slice(1);
  const isCompare = dest === 'compare';
  if (!isCompare) current = themes.includes(dest) ? dest : 'sky';
  const theme = isCompare ? 'compare' : current;
  root.dataset.theme = theme;
  $('meta[name=theme-color]').content = colors[theme];
  $('.stage').hidden = isCompare;
  $('.comparison').hidden = !isCompare;
  $('footer').hidden = isCompare;
  const links = all('nav a, .compare-toggle');
  for (const link of links) {
    if (link.hash === '#' + theme) {
      link.setAttribute('aria-current', 'page');
      document.title = 'Grom · ' + link.textContent;
    } else link.removeAttribute('aria-current');
  }
  $('.selector span').textContent = '0' + (themes.indexOf(current) + 1) + ' / 03';
  if (isCompare) {
    if (dialog.open) dialog.close();
  } else {
    renderArtwork();
    renderFace();
  }
  window.scrollTo(0, 0);
}

function move(step) {
  const i = (themes.indexOf(current) + themes.length + step) % themes.length;
  location.hash = themes[i];
}

stateButtons.forEach(b => b.addEventListener('click', () => {
  phase = b.dataset.choice;
  renderFace();
}));
$('.dial').addEventListener('click', () => {
  phase = phases[(phases.indexOf(phase) + 1)%phases.length];
  renderFace();
});
all('[data-move]').forEach(button => button.addEventListener('click', () => move(Number(button.dataset.move))));
$('.artwork').addEventListener('click', () => dialog.showModal());
$('.close').addEventListener('click', () => dialog.close());
dialog.addEventListener('click', e => {
  if (e.target === dialog) dialog.close();
});
window.addEventListener('keydown', e => {
  if (e.altKey || e.ctrlKey || e.metaKey || e.shiftKey || root.dataset.theme === 'compare') return;
  if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
    e.preventDefault();
    move(e.key === 'ArrowLeft' ? -1 : 1);
  }
});
window.addEventListener('hashchange', route);
route();
