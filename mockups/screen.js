// Table 7 bill screen, shared by the flat screen and the table scene.
// renderScreen(el, {notifications: bool})

function avatar({ bg, skin, hair, style }) {
  const hairPath = {
    short: '<path d="M14 21c0-8 5-12 10-12s10 4 10 12c-2-4-6-6-10-6s-8 2-10 6z"/>',
    bob: '<path d="M13 26c-1-11 4-17 11-17s12 6 11 17l-3 1c0-6-3-10-8-11-5 1-8 5-8 11z"/>',
    bun: '<circle cx="24" cy="8" r="4"/><path d="M14 22c0-8 5-11 10-11s10 3 10 11c-3-4-6-5-10-5s-7 1-10 5z"/>',
    curly: '<path d="M13 22c-1-5 1-9 4-10 1-3 4-4 7-3 3-1 6 0 7 3 3 1 5 5 4 10-2-3-5-5-11-5s-9 2-11 5z"/>',
  }[style];
  return `<svg viewBox="0 0 48 48" aria-hidden="true">
    <circle cx="24" cy="24" r="24" fill="${bg}"/>
    <path d="M8 46c2-8 8-12 16-12s14 4 16 12" fill="${hair === '#2B2A28' ? '#3A6E8F' : '#2F4858'}" opacity=".9"/>
    <rect x="20.5" y="27" width="7" height="8" rx="3" fill="${skin}"/>
    <ellipse cx="24" cy="22" rx="9" ry="10" fill="${skin}"/>
    <g fill="${hair}">${hairPath}</g>
    <circle cx="20.6" cy="23" r="1" fill="#2B2A28"/><circle cx="27.4" cy="23" r="1" fill="#2B2A28"/>
    <path d="M21.5 27.3c1.5 1.2 3.5 1.2 5 0" stroke="#2B2A28" stroke-width="1.1" fill="none" stroke-linecap="round"/>
  </svg>`;
}

const MEMBERS = [
  { name: 'Ana', amount: '12.00', status: 'paid', label: 'Paid', av: { bg: '#F6D9C6', skin: '#E9B48F', hair: '#5A3A28', style: 'bob' } },
  { name: 'Marco', amount: '15.50', status: 'paid', label: 'Paid', av: { bg: '#D6E6E2', skin: '#C98E66', hair: '#2B2A28', style: 'short' } },
  { name: 'Lena', amount: '18.00', status: 'auth', label: 'Authorized', av: { bg: '#EDE3F3', skin: '#F1C9A5', hair: '#C98A3E', style: 'bun' } },
  { name: 'Omer', amount: '22.00', status: 'pending', label: 'Pending', you: true, av: { bg: '#F3E7C9', skin: '#B97C55', hair: '#2B2A28', style: 'curly' } },
];

function renderScreen(el, opts = {}) {
  const rows = MEMBERS.map(m => `
    <li class="member${m.you ? ' you' : ''}">
      <span class="av">${avatar(m.av)}</span>
      <span class="who"><span class="nm">${m.name}${m.you ? ' <span class="me">You</span>' : ''}</span>
        <span class="chip ${m.status}"><i></i>${m.label}</span></span>
      <span class="amt">€&#8239;${m.amount}</span>
    </li>`).join('');

  const notes = opts.notifications ? `
    <div class="notes" aria-label="Notifications">
      <div class="note">
        <span class="app-ic">÷</span>
        <div class="note-body"><div class="note-top"><b>Shared Costs</b><span>now</span></div>
          <p>Marco paid €&#8239;15.50 for Table 7.</p></div>
      </div>
      <div class="note">
        <span class="app-ic">÷</span>
        <div class="note-body"><div class="note-top"><b>Payments</b><span>1m ago</span></div>
          <p>Payment executed via Stripe · Ref. <code>pi_3Q…8x2</code> · Authorized and captured.</p></div>
      </div>
    </div>` : '';

  el.innerHTML = `
  <div class="screen${opts.notifications ? ' has-notes' : ''}">
    <div class="statusbar"><b>9:41</b>
      <span class="sb-ic"><svg viewBox="0 0 18 12"><rect x="0" y="8" width="3" height="4" rx=".7"/><rect x="5" y="5.5" width="3" height="6.5" rx=".7"/><rect x="10" y="3" width="3" height="9" rx=".7"/><rect x="15" y="0" width="3" height="12" rx=".7"/></svg>
        <svg viewBox="0 0 27 13"><rect x=".5" y=".5" width="23" height="12" rx="3.5" fill="none" stroke="currentColor" opacity=".4"/><rect x="2" y="2" width="17" height="9" rx="2"/><rect x="24.6" y="4.2" width="1.6" height="4.6" rx=".8" opacity=".4"/></svg></span>
    </div>
    ${notes}
    <header class="nav">
      <span class="back"><svg viewBox="0 0 12 20"><path d="M10 2 2 10l8 8"/></svg>Tables</span>
      <h1>Table 7 · Lunch</h1>
      <p class="meta">4 people · split by item · 10% tip</p>
    </header>

    <section class="progress" aria-label="Collected so far">
      <div class="fig"><span class="big">€&#8239;67.50</span><span class="of">of €&#8239;90.00 collected</span></div>
      <div class="bar" role="progressbar" aria-valuenow="75" aria-valuemin="0" aria-valuemax="100"><span style="width:75%"></span></div>
      <div class="bar-legend"><span>75%</span><span>€&#8239;22.50 to go</span></div>
    </section>

    <h2 class="sec">Members</h2>
    <ul class="members">${rows}</ul>

    <div class="summary" aria-label="Bill total">
      <div><span>Items</span><b>€&#8239;81.80</b></div>
      <div><span>Tip 10%</span><b>€&#8239;8.20</b></div>
      <div><span>Total</span><b>€&#8239;90.00</b></div>
    </div>

    <div class="cta">
      <button>Pay my share · €&#8239;22.00</button>
      <p>Card held now, charged when the table closes.</p>
    </div>
    <div class="home-ind"></div>
  </div>`;
}
