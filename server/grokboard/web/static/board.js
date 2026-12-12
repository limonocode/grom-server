const notice = document.querySelector('#notice');
const errors = JSON.parse(notice.dataset.errors);
const token = document.querySelector('meta[name=csrf]').content;

function showTab() {
  const hash = location.hash.slice(1);
  const tab = ['memory','activity','account'].includes(hash) ? hash : 'boards';
  document.querySelectorAll('.view').forEach(section => section.hidden = section.id !== tab);
  document.querySelectorAll('nav a').forEach(a => {
    if (a.hash === '#' + tab) a.setAttribute('aria-current','page');
    else a.removeAttribute('aria-current');
  });
  if (hash === 'pair') document.querySelector('#pair input')?.focus();
  else window.scrollTo(0,0);
}
window.addEventListener('hashchange', showTab);
showTab();

const viewer = document.querySelector('#poster-view');
if (viewer) {
  viewer.querySelector('.close').addEventListener('click', () => viewer.close());
  viewer.addEventListener('click', event => {
    if (event.target === viewer) viewer.close();
  });
}

function updateSkin(board, input) {
  const skin = input.value;
  board.dataset.skin = document.documentElement.dataset.skin = skin;
  const image = board.querySelector('.poster img');
  image.src = '/static/skins/' + skin + '.png';
  image.alt = 'Grom · ' + input.dataset.title;
  board.querySelector('.skin-name').textContent = input.dataset.title;
  board.querySelector('.index').textContent = input.dataset.index;
}

function formValues(form) {
  const inputs = new FormData(form);
  const data = Object.fromEntries(inputs);
  if (form.classList.contains('settings')) {
    data.wake = data.wake === 'touch_only' ? {mode:'touch_only'} : {mode:'preset',preset:data.wake};
    data.extras = inputs.getAll('extras');
    for (const key of ['memory','observer']) data[key] = inputs.has(key);
    for (const key of ['speed','timezone_offset','pity']) data[key] = Number(data[key]);
  }
  return data;
}

// Keep edited fields local to this board. A save on another board preserves the preview.
const saved = new WeakMap();
document.querySelectorAll('.board').forEach(board => {
  const form = board.querySelector('.settings');
  const status = form.querySelector('.save-state');
  const initialStatus = status.textContent;
  const saveButton = form.querySelector('.save button');
  saveButton.disabled=true;
  saved.set(form, formValues(form));
  form.addEventListener('change', event => {
    if (event.target.name === 'skin') updateSkin(board, event.target);
    if (event.target.name === 'voice') {
      board.querySelector('.current-voice').textContent = event.target.selectedOptions[0].textContent;
    }
  });
  form.addEventListener('input', () => {
    const changed = JSON.stringify(formValues(form)) !== JSON.stringify(saved.get(form));
    saveButton.disabled = !changed;
    status.textContent = changed ? status.dataset.preview : status.dataset.latest || initialStatus;
  });
  board.querySelector('.poster').addEventListener('click', () => {
    const src = board.querySelector('.poster img');
    const full = viewer.querySelector('img');
    full.src = src.src;
    full.alt = src.alt;
    viewer.showModal();
  });
});

document.querySelectorAll('form[data-path]').forEach(form => form.addEventListener('submit',async e => {
  e.preventDefault();
  const button = e.submitter;
  const values = formValues(form);
  const baseline = saved.get(form);
  // Only send settings the owner actually changed. This preserves physical changes
  // and firmware options that have no matching control in this browser.
  const data = baseline ? Object.fromEntries(Object.entries(values).filter(
    ([key, value]) => JSON.stringify(value) !== JSON.stringify(baseline[key])
  )) : values;
  if (baseline && !Object.keys(data).length) return;
  if (button) button.disabled=true;
  notice.hidden=true;
  try {
    const resp=await fetch('/api/v1/'+form.dataset.path,{
      method:button?.dataset.method || form.dataset.method || 'POST',
      headers:{'Content-Type':'application/json','X-CSRF-Token':token},
      body:JSON.stringify(data)
    });
    const answer=await resp.json();
    if (!resp.ok) throw new Error(answer.error);
    if (baseline) {
      saved.set(form, values);
      const status = form.querySelector('.save-state');
      status.dataset.latest = status.dataset.saved;
      status.textContent = JSON.stringify(formValues(form)) === JSON.stringify(values)
        ? status.dataset.saved : status.dataset.preview;
      if ('name' in data) form.closest('.board').querySelector('.board-name').textContent=answer.name;
    } else if (form.querySelector('output')) {
      form.querySelector('output').textContent=answer.invite || answer.command;
    } else {
      if (location.hash==='#pair') history.replaceState(null,'','#boards');
      location.reload();
    }
  } catch(err) {
    notice.textContent = errors[err.message] || (err instanceof TypeError
      ? errors['Connection failed'] : errors['Could not save your changes']);
    notice.hidden=false;
    notice.scrollIntoView();
  } finally {
    if (button) button.disabled = Boolean(baseline) &&
      JSON.stringify(formValues(form)) === JSON.stringify(saved.get(form));
  }
}));

document.querySelectorAll('.sample').forEach(button=>{
  const voice = button.form.elements.voice;
  const audio = button.form.querySelector('audio');
  const update = () => {
    button.disabled=!button.dataset.samples.split(',').includes(voice.value);
    audio.pause();
    audio.hidden=true;
  };
  voice.addEventListener('change',update);
  update();
  button.addEventListener('click',()=>{
    audio.src='/api/v1/voices/'+voice.value+'/sample';
    audio.hidden=false;
    audio.play();
  });
});
