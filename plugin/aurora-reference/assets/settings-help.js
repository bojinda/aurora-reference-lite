(function () {
    'use strict';
    let activeHelp = null;
    function positionHelp() {
        if (!activeHelp) return;
        const {trigger, panel} = activeHelp;
        const anchor = trigger.getBoundingClientRect();
        const viewport = window.visualViewport;
        const leftEdge = viewport?.offsetLeft ?? 0;
        const topEdge = viewport?.offsetTop ?? 0;
        const width = viewport?.width ?? document.documentElement.clientWidth;
        const height = viewport?.height ?? document.documentElement.clientHeight;
        const rightEdge = leftEdge + width;
        const bottomEdge = topEdge + height;
        const margin = 8;
        const below = Math.max(0, bottomEdge - anchor.bottom - 2 * margin);
        const above = Math.max(0, anchor.top - topEdge - 2 * margin);
        panel.style.maxWidth = width - 2 * margin + 'px';
        const openAbove = panel.scrollHeight > below && above > below;
        panel.style.maxHeight = Math.min(height - 2 * margin, Math.max(above, below)) + 'px';
        const left = Math.min(anchor.left, rightEdge - panel.offsetWidth - margin);
        const top = openAbove ? anchor.top - panel.offsetHeight - margin : anchor.bottom + margin;
        panel.style.left = Math.max(leftEdge + margin, left) + 'px';
        panel.style.top = Math.max(topEdge + margin, Math.min(top, bottomEdge - panel.offsetHeight - margin)) + 'px';
    }
    function closeHelp(restoreFocus = false) {
        if (!activeHelp) return;
        const {trigger, panel} = activeHelp;
        panel.hidden = true;
        trigger.setAttribute('aria-expanded', 'false');
        activeHelp = null;
        if (restoreFocus) trigger.focus({preventScroll: true});
    }
    document.addEventListener('click', event => {
        const trigger = event.target.closest?.('[data-setting-help]');
        if (trigger) {
            const panel = document.getElementById(trigger.getAttribute('aria-controls'));
            if (!panel) return;
            event.preventDefault();
            const wasOpen = activeHelp?.trigger === trigger;
            closeHelp(wasOpen);
            if (wasOpen) return;
            activeHelp = {trigger, panel};
            trigger.setAttribute('aria-expanded', 'true');
            panel.hidden = false;
            positionHelp();
            panel.focus({preventScroll: true});
        } else if (activeHelp) {
            if (!activeHelp.trigger.parentElement.contains(event.target)) closeHelp();
            else if (activeHelp.trigger.closest('summary') && activeHelp.panel.contains(event.target)) event.preventDefault();
        }
    });
    document.addEventListener('focusin', event => {
        if (activeHelp && !activeHelp.trigger.contains(event.target) && !activeHelp.panel.contains(event.target)) {
            closeHelp();
        }
    });
    document.addEventListener('keydown', event => {
        if (event.key === 'Escape' && activeHelp) {
            event.preventDefault();
            closeHelp(true);
        }
    });
    window.addEventListener('scroll', positionHelp, true);
    window.addEventListener('resize', positionHelp);
    window.visualViewport?.addEventListener('scroll', positionHelp);
    window.visualViewport?.addEventListener('resize', positionHelp);
}());
