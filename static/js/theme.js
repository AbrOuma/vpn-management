// Runs before the page is drawn, so a dark page never flashes white
(function () {
    'use strict';
    const system = matchMedia('(prefers-color-scheme: dark)');
    const saved  = () => { try { return localStorage.getItem('theme') || 'system'; } catch { return 'system'; } };
    const apply  = () => {
        const choice = saved();
        document.documentElement.dataset.bsTheme = choice === 'system' ? (system.matches ? 'dark' : 'light') : choice;
        document.querySelectorAll('[data-theme]').forEach(b => b.setAttribute('aria-pressed', b.dataset.theme === choice));
    };
    apply();
    system.addEventListener('change', apply);
    // Other open tabs follow
    window.addEventListener('storage', apply);
    document.addEventListener('DOMContentLoaded', apply);
    document.addEventListener('click', event => {
        const button = event.target.closest('[data-theme]');
        if (!button) return;
        try { localStorage.setItem('theme', button.dataset.theme); } catch { /* Private windows may refuse */ }
        apply();
    });
})();
