(function () {
    'use strict';

    const $  = (selector, root = document) => root.querySelector(selector);
    const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

    // Text helpers. The Python versions live in apps/server/templatetags/vpn.py

    function ago(ts) {
        if (!ts) return 'Never';
        const seconds = Math.max(0, Math.floor(Date.now() / 1000 - ts));
        if (seconds < 60) return seconds + ' s ago';
        if (seconds < 3600) return Math.floor(seconds / 60) + ' min ago';
        if (seconds < 86400) return Math.floor(seconds / 3600) + ' h ago';
        const days = Math.floor(seconds / 86400);
        if (days >= 7) {
            const date = new Date(ts * 1000);
            const month = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'][date.getMonth()];
            const year = date.getFullYear();
            return date.getDate() + ' ' + month + (year === new Date().getFullYear() ? '' : ' ' + year);
        }
        return days + (days === 1 ? ' day ago' : ' days ago');
    }

    function traffic(bytes) {
        if (!bytes) return '0 B';
        const units = ['B', 'KB', 'MB', 'GB', 'TB'];
        const power = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), 4);
        const value = bytes / Math.pow(1024, power);
        return (power && value < 100 ? value.toFixed(1) : Math.round(value)) + ' ' + units[power];
    }

    const WORDS = {
        online: 'Online', offline: 'Offline', never: 'Never connected', disabled: 'Disabled', revoked: 'Revoked',
        suspended: 'Owner suspended', ended: 'Access ended', up: 'Running', stopped: 'Stopped', unreachable: 'Unreachable',
        unchecked: 'Not checked yet', provisioning: 'Setting up', failed: 'Setup failed',
    };

    function setStatus(element, status) {
        const row     = element.closest('tr');
        const changed = element.isConnected && !element.classList.contains('st-' + status);
        if (row && changed) {
            // Shown at full strength once, then the transition in the CSS lets it fade
            row.classList.add('changed');
            setTimeout(() => row.classList.remove('changed'), 400);
        }
        element.className    = 'st st-' + status;
        element.textContent  = WORDS[status] || status;
    }

    function updateTimes() {
        $$('[data-ts]').forEach(el => { el.textContent = ago(Number(el.dataset.ts)); });
    }

    // Buttons show progress and cannot be pressed twice

    document.addEventListener('submit', event => {
        const form = event.target;
        if (event.defaultPrevented || form.method !== 'post') return;
        const button = event.submitter || $('button[type=submit]', form);
        if (!button || button.dataset.noWait !== undefined) return;
        // Disabled after the browser collected the form data, so the button value is still sent
        setTimeout(() => {
            button.dataset.label = button.innerHTML;
            button.disabled      = true;
            button.innerHTML     = '<span class="spinner-border spinner-border-sm me-2" aria-hidden="true"></span>';
            button.append((button.dataset.working || 'Working') + '...');
        });
    });
    // Coming back with the browser back button must not leave a dead button behind
    window.addEventListener('pageshow', event => {
        if (!event.persisted) return;
        $$('button[data-label]').forEach(b => { b.disabled = false; b.innerHTML = b.dataset.label; });
    });

    // One confirmation dialog for the whole app, filled from the button that opened it

    const confirmModal = $('#confirmModal');
    if (confirmModal) {
        const form   = $('form', confirmModal);
        const submit = $('button[type=submit]', form);
        const typed  = $('[data-c=typed]', form);
        const input  = $('input', typed);
        let   expected = '';

        confirmModal.addEventListener('show.bs.modal', event => {
            const d = event.relatedTarget.dataset;
            form.action = d.url;
            $('[data-c=title]', form).textContent = d.title;
            $('[data-c=body]', form).textContent  = d.body || '';
            submit.textContent     = d.label || d.title;
            submit.dataset.working = d.working || 'Working';
            submit.className       = 'btn ' + (d.tone === 'danger' ? 'btn-danger' : 'btn-primary');

            const extra = $('[data-c=extra]', form);
            extra.replaceChildren();
            const fields = d.fields ? JSON.parse(d.fields) : {};
            const addField = (name, value) => {
                const hidden = document.createElement('input');
                hidden.type = 'hidden'; hidden.name = name; hidden.value = value;
                extra.append(hidden);
            };
            Object.entries(fields).forEach(([name, value]) => addField(name, value));
            if (d.bulk) {
                addField('action', d.bulk);
                $$('.pick-row:checked').forEach(box => addField('device_ids', box.value));
            }

            expected        = d.typeName || '';
            typed.hidden    = !expected;
            input.value     = '';
            input.required  = Boolean(expected);
            input.disabled  = !expected;
            $('[data-c=name]', typed).textContent = expected;
            submit.disabled = Boolean(expected);
        });
        confirmModal.addEventListener('shown.bs.modal', () => (expected ? input : submit).focus());
        input.addEventListener('input', () => { submit.disabled = input.value.trim() !== expected; });
    }
    $$('[data-match-name]').forEach(field => {
        const button = $('button[type=submit]', field.form);
        field.addEventListener('input', () => { button.disabled = field.value.trim() !== field.dataset.matchName; });
    });

    // Questions that need the password again
    const passwordModal = $('#passwordModal');
    if (passwordModal) passwordModal.addEventListener('show.bs.modal', event => {
        const d = event.relatedTarget.dataset;
        const button = $('button[type=submit]', passwordModal);
        $('form', passwordModal).action = d.url;
        $('[data-c=title]', passwordModal).textContent = d.title;
        $('[data-c=body]', passwordModal).textContent  = d.body;
        button.textContent = d.label;
        button.className   = 'btn ' + (d.tone === 'danger' ? 'btn-danger' : 'btn-primary');
        $('[name=password]', passwordModal).value = '';
    });

    // Decline a device request, with a reason
    const declineModal = $('#declineModal');
    if (declineModal) {
        declineModal.addEventListener('show.bs.modal', event => {
            $('form', declineModal).action = event.relatedTarget.dataset.url;
            $('[data-c=title]', declineModal).textContent = event.relatedTarget.dataset.title;
            $('[name=answer]', declineModal).value = '';
        });
        declineModal.addEventListener('shown.bs.modal', () => $('[name=answer]', declineModal).focus());
    }

    // Destinations of a group

    const access = $('[data-access]');
    if (access) {
        const rules = $('[data-access-rules]', access);
        const rows  = $('[data-rows]', rules);
        const total = $('[name=rules-TOTAL_FORMS]', rules);
        const show  = () => {
            rules.hidden = $('[name=limited]:checked', access)?.value !== 'True';
            $('[data-rows-empty]', rules).hidden = $$('[data-row]', rows).some(row => !row.hidden);
            $('table', rules).hidden = !$('[data-rows-empty]', rules).hidden;
        };
        const label = row => $$('input, select', row).forEach((field, i) => {
            if (field.type !== 'hidden') {
                field.classList.add(field.tagName === 'SELECT' ? 'form-select' : 'form-control');
                field.setAttribute('aria-label', ['Description', 'Address or network', 'Protocol', 'Ports'][
                    ['description', 'destination', 'protocol', 'ports'].indexOf(field.name.split('-').pop())] || 'Remove');
            }
        });
        $$('[data-row]', rows).forEach(label);
        $('[data-row-add]', rules).addEventListener('click', () => {
            const blank = $('[data-row-blank]', rules).innerHTML.replaceAll('__prefix__', total.value);
            rows.insertAdjacentHTML('beforeend', blank);
            total.value = Number(total.value) + 1;
            const row = rows.lastElementChild;
            label(row);
            show();
            $('[name$=description]', row).focus();
        });
        rules.addEventListener('click', event => {
            const button = event.target.closest('[data-row-remove]');
            if (!button) return;
            const row = button.closest('[data-row]');
            $('[name$=DELETE]', row).checked = true;
            row.hidden = true;
            show();
        });
        access.addEventListener('change', show);
        show();
    }

    // Copy and reveal

    document.addEventListener('click', async event => {
        const copy = event.target.closest('[data-copy]');
        if (copy) {
            const source = $(copy.dataset.copy);
            let   text   = 'value' in source ? source.value : source.textContent;
            if (copy.dataset.copyFill) text = text.replace('YOUR_TOKEN', $(copy.dataset.copyFill).value);
            const label  = copy.innerHTML;
            try {
                await navigator.clipboard.writeText(text);
                copy.textContent = 'Copied';
            } catch {
                copy.textContent = 'Press Ctrl+C';
                if (source.select) { source.type = 'text'; source.select(); }
            }
            setTimeout(() => { copy.innerHTML = label; }, 1600);
        }
        const reveal = event.target.closest('[data-reveal]');
        if (reveal) {
            const field = $(reveal.dataset.reveal);
            const show  = field.type === 'password';
            field.type  = show ? 'text' : 'password';
            reveal.textContent = show ? 'Hide' : 'Show';
        }
    });

    // Tabs remember their place in the address bar

    const tabs = $$('[data-bs-toggle=tab]');
    if (tabs.length) {
        const openFromHash = () => {
            const tab = tabs.find(t => t.dataset.bsTarget === location.hash.replace('#', '#tab-'));
            if (tab) bootstrap.Tab.getOrCreateInstance(tab).show();
        };
        tabs.forEach(tab => tab.addEventListener('shown.bs.tab', () => {
            history.replaceState(null, '', tab.dataset.bsTarget.replace('#tab-', '#'));
        }));
        window.addEventListener('hashchange', openFromHash);
        openFromHash();
    }

    // Filtering and selecting table rows

    const filters = $('[data-filters]');
    if (filters) {
        const table  = $('[data-filter-table]');
        const none   = $('[data-filter-none]');
        const params = new URLSearchParams(location.search);
        const fields = $$('input, select', filters);
        fields.forEach(f => { if (params.get(f.name)) f.value = params.get(f.name); });

        const apply = () => {
            const wanted = Object.fromEntries(fields.map(f => [f.name, f.value.trim().toLowerCase()]));
            let shown = 0;
            $$('tbody tr', table).forEach(row => {
                const visible = Object.entries(wanted).every(([name, value]) => {
                    if (!value) return true;
                    if (name === 'q') return row.dataset.search.includes(value);
                    if (name === 'status' && value === 'blocked') return ['disabled', 'revoked', 'suspended', 'ended'].includes(row.dataset.status);
                    return row.dataset[name] === value;
                });
                row.hidden = !visible;
                shown += visible;
                const box = $('.pick-row', row);
                if (!visible && box) box.checked = false;
            });
            none.hidden  = shown > 0;
            table.hidden = shown === 0;
            updateBulk();
        };
        fields.forEach(f => f.addEventListener('input', apply));
        filters.addEventListener('submit', event => event.preventDefault());
        window.applyFilters = apply;
        setTimeout(apply);
    }

    function updateBulk() {
        const bar = $('[data-bulk-bar]');
        if (!bar) return;
        const boxes  = $$('.pick-row').filter(box => !box.closest('tr').hidden);
        const picked = boxes.filter(box => box.checked).length;
        bar.hidden   = picked === 0;
        $('[data-bulk-count]', bar).textContent = picked + (picked === 1 ? ' device selected' : ' devices selected');
        const all = $('.pick-all');
        all.checked       = picked > 0 && picked === boxes.length;
        all.indeterminate = picked > 0 && picked < boxes.length;
    }
    document.addEventListener('change', event => {
        if (event.target.matches('.pick-all')) {
            $$('.pick-row').forEach(box => { if (!box.closest('tr').hidden) box.checked = event.target.checked; });
        }
        if (event.target.matches('.pick-all, .pick-row')) updateBulk();
    });
    const clear = $('[data-bulk-clear]');
    if (clear) clear.addEventListener('click', () => { $$('.pick-row').forEach(b => { b.checked = false; }); updateBulk(); });

    // Address map

    $$('.map').forEach(map => {
        const read = $('.map-read', map);
        const idle = read.textContent;
        const show = event => {
            const cell = event.target.closest('.map-grid .cell');
            read.textContent = cell && cell.dataset.info ? cell.dataset.info : idle;
        };
        map.addEventListener('mouseover', show);
        map.addEventListener('focusin', show);
        map.addEventListener('mouseleave', () => { read.textContent = idle; });
    });

    // Live data. The server answers from its database, so this is cheap.

    const live = $('[data-live]');
    if (live) {
        let known = null;

        const signature = servers => JSON.stringify(Object.entries(servers).map(
            ([id, s]) => [id, s.state, s.sync, s.pending, s.unknown, s.drift, s.error]
        ));

        // Notices and buttons depend on the server state, so they are fetched again when it changes
        const reloadParts = async () => {
            const page = new DOMParser().parseFromString(await (await fetch(location.href)).text(), 'text/html');
            $$('[data-live-part]').forEach(part => {
                const fresh = $('[data-live-part="' + part.dataset.livePart + '"]', page);
                const open = $('details[data-keep-open]', part)?.open;
                if (fresh) part.innerHTML = fresh.innerHTML;
                if (open && $('details[data-keep-open]', part)) $('details[data-keep-open]', part).open = true;
            });
            updateTimes();
        };

        const put = (root, name, value, change) => {
            $$('[data-f=' + name + ']', root).forEach(el => change ? change(el, value) : (el.textContent = value));
        };

        const poll = async () => {
            if (document.hidden) return;
            let data;
            try {
                const response = await fetch(live.dataset.live, { headers: { Accept: 'application/json' } });
                if (response.redirected) { location.reload(); return; }
                data = await response.json();
            } catch {
                return;
            }
            Object.entries(data.devices).forEach(([id, d]) => {
                $$('[data-device="' + id + '"]').forEach(root => {
                    if (root.matches('.cell')) {
                        root.className   = 'cell cell-' + d.status;
                        root.dataset.info = root.dataset.info.replace(/[^,]*$/, ' ' + WORDS[d.status].toLowerCase());
                        return;
                    }
                    root.dataset.status = d.status;
                    put(root, 'status', d.status, setStatus);
                    put(root, 'problem', d.problem);
                    put(root, 'received', traffic(d.received));
                    put(root, 'sent', traffic(d.sent));
                    put(root, 'endpoint', d.endpoint || 'None');
                    put(root, 'handshake', d.handshake, (el, ts) => { el.dataset.ts = ts || ''; });
                });
            });
            Object.entries(data.servers).forEach(([id, s]) => {
                $$('[data-server-live="' + id + '"]').forEach(root => {
                    put(root, 'state', s.state, setStatus);
                    put(root, 'online', s.online);
                    put(root, 'checked', s.checked, (el, ts) => { el.dataset.ts = ts || ''; });
                });
            });
            $$('[data-count]').forEach(el => { el.textContent = data.counts[el.dataset.count]; });
            updateTimes();
            if (window.applyFilters && $('[name=status]', filters || document)?.value) window.applyFilters();

            const now = signature(data.servers);
            if (known !== null && known !== now) await reloadParts();
            known = now;
        };

        const refresh = $('[data-refresh]');
        if (refresh) refresh.addEventListener('click', async () => {
            const label = refresh.innerHTML;
            refresh.disabled    = true;
            refresh.textContent = 'Checking...';
            try {
                await fetch(refresh.dataset.refresh, {
                    method: 'POST', headers: { 'X-CSRFToken': refresh.dataset.csrf },
                });
                await poll();
                await reloadParts();
            } finally {
                refresh.disabled  = false;
                refresh.innerHTML = label;
            }
        });

        setTimeout(poll, 1500);
        setInterval(poll, 5000);
        document.addEventListener('visibilitychange', () => { if (!document.hidden) poll(); });
    }
    updateTimes();
    setInterval(updateTimes, 5000);

    // Setup progress of a new server

    const setup = $('[data-setup]');
    if (setup) {
        const log = $('.log', setup);
        const timer = setInterval(check, 2000);
        async function check() {
            let data;
            try { data = await (await fetch(setup.dataset.setup)).json(); } catch { return; }
            if (data.log && data.log !== log.textContent) {
                const atEnd     = log.scrollHeight - log.scrollTop - log.clientHeight < 40;
                log.textContent = data.log;
                if (atEnd) log.scrollTop = log.scrollHeight;
            }
            if (data.status !== setup.dataset.status) {
                clearInterval(timer);
                // The page then shows the result above the full log
                location.reload();
            }
        }
        if (setup.dataset.status === 'provisioning') check(); else clearInterval(timer);
    }
})();
