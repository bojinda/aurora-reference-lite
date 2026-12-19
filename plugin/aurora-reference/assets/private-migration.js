(() => {
    const panel = document.querySelector('[data-migration-admin]');
    if (!panel) return;
    const start = panel.querySelector('[data-migration-start]');
    const exportButton = start.querySelector('[data-export]');
    const upload = panel.querySelector('[data-migration-upload]');
    const archive = upload.elements.archive;
    const review = panel.querySelector('[data-migration-review]');
    const status = panel.querySelector('[data-migration-status]');
    const actions = panel.querySelector('[data-migration-actions]');
    const help = panel.querySelector('[data-migration-help]');
    let state = {};
    let working = false;
    let requestedExport = null;

    async function request(operation, fields = {}) {
        const body = new FormData();
        for (const [key, value] of Object.entries(fields)) body.set(key, value);
        body.set('operation', operation);
        body.set('action', panel.dataset.action);
        body.set('_wpnonce', panel.dataset.nonce);
        if (state.id) body.set('id', state.id);
        const response = await fetch(panel.dataset.endpoint, {method:'POST', credentials:'same-origin', body});
        if (response.status === 401 || response.status === 403) throw new Error('Reload the page and sign in again to continue.');
        if (!response.headers.get('content-type')?.includes('application/json')) throw new Error('WordPress did not return transfer status. Reload this page to resume.');
        const reply = await response.json();
        if (!reply.success) throw new Error(reply.data?.message || 'The request was refused.');
        return reply.data;
    }

    function disableTransferControls(disabled) {
        exportButton.disabled = disabled;
        archive.disabled = disabled;
    }

    async function run(action) {
        if (working) return;
        working = true;
        disableTransferControls(true);
        try { await action(); }
        catch (error) {
            requestedExport = null;
            status.textContent = state.phase ? error.message : 'Could not load transfer status. ' + error.message;
            actions.replaceChildren();
            button('Refresh status', refresh);
            if (help) actions.append(help.content.cloneNode(true));
        } finally {
            working = false;
            disableTransferControls(!state.phase || Boolean(state.busy));
        }
    }

    function button(title, action, primary = false) {
        const control = document.createElement('button');
        control.type = 'button';
        control.className = primary ? 'button button-primary' : 'button';
        control.textContent = title;
        control.addEventListener('click', () => run(action));
        actions.append(control, ' ');
    }

    function summary(info) {
        review.hidden = false;
        const totals = info.ledger.rows;
        const records = document.createElement('p');
        records.textContent = [
            info.publications + ' publications', info.indexes + ' compatible indexes',
            ...(info.retired_indexes ? [info.retired_indexes + ' retired indexes omitted'] : []),
            ...(info.retired_description_files ? [info.retired_description_files + ' retired description records omitted'] : []),
            info.wordpress.problem_reports + ' problem reports',
            info.wordpress.resolution_history + ' resolution records',
            (totals.requests + totals.embedding_operation) + ' historical operations',
            totals.quota_policy_audit + ' quota audits'
        ].join(' · ');
        review.append(records);
        for (const [label, values] of [
            ['Publication permission requiring review',info.manual.publish ? ['Administrator publication'] : []],
            ['Collections with reduced access',info.manual.collections]
        ]) {
            if (values.length) {
                const p = document.createElement('p');
                p.textContent = label + ' — ' + values.join(', ');
                review.append(p);
            }
        }
        if (info.retention?.requires_adoption) {
            const p = document.createElement('p');
            p.textContent = 'The existing retention policy for historical reports is ' + info.retention.days + ' days after closure.';
            review.append(p);
        }
    }

    function failureMessage(error, phase) {
        if (!error || error === 'interrupted') return 'The transfer was interrupted. Retry to continue.';
        if (/not_empty|competing_history/.test(error)) return 'The destination changed during restore. Check the current transfer and try again.';
        if (/busy|pending|source_changed|release_lock/.test(error)) return 'The assistant was busy. Retry when the current operation finishes.';
        if (error === 'migration_format_unsupported') return 'This archive format is unsupported. Choose a compatible assistant ZIP.';
        if (error === 'migration_archive_space') return 'Free space in the private workspace and retry. Import needs room for the ZIP, its extracted files and the prepared restore.';
        if (/^migration_archive_(member|directory)_limit$/.test(error)) return 'The ZIP has too many entries or its directory exceeds the supported size. Check the backup limits and verify that you selected an Aurora backup.';
        if (error === 'migration_transfer_timeout') return 'The transfer did not finish within five minutes. Retry on storage that can read and write the archive faster.';
        if (/limit|space|timeout/.test(error)) return 'The transfer exceeded a host or archive limit. Check available storage and the size of the ZIP.';
        if (phase === 'check') return 'The archive failed validation. Choose an intact, compatible assistant ZIP. (' + error + ')';
        return 'The transfer could not finish. Retry after checking the assistant state. (' + error + ')';
    }

    async function refresh() {
        if (!state.phase) {
            status.textContent = 'Loading transfer status…';
            actions.replaceChildren();
        }
        state = await request('status');
        const {phase, busy, ready, error} = state;
        actions.replaceChildren();
        review.replaceChildren();
        review.hidden = true;
        const finished = phase === 'completed' || (phase === 'export' && ready);
        start.hidden = !(phase === 'idle' || finished);
        upload.hidden = !(phase === 'idle' || finished || phase === 'upload');
        status.textContent = '';
        if (busy) {
            status.textContent = {export:'Preparing your export…',check:'Checking the archive…',install:'Installing assistant data…'}[phase] || 'Working…';
            window.setTimeout(() => run(refresh), 1000);
            return;
        }
        if (phase === 'idle' || phase === 'completed') {
            if (state.summary) {
                summary(state.summary);
                status.textContent = 'Backup restored. Research is paused. Review accounting and reconnect OpenAI before enabling research.';
            }
            return;
        }
        if (phase === 'cleanup') {
            status.textContent = 'A transfer directory still needs cleanup.';
            button('Retry cleanup', () => step('cancel'));
            return;
        }
        if (phase === 'reset') {
            status.textContent = 'The confirmed restore is incomplete. The uploaded ZIP is still available.';
            button('Retry restore', () => step('approve', {confirmation:'replace'}), true);
            return;
        }
        if (state.expired) {
            status.textContent = 'This transfer expired.';
            button('Start over', () => step('cancel'));
            if (help) actions.append(help.content.cloneNode(true));
            return;
        }
        if (phase === 'export' && ready) {
            const link = document.createElement('a');
            link.href = state.download;
            link.className = 'button button-primary';
            link.textContent = 'Download backup ZIP';
            status.textContent = 'Your temporary backup ZIP is ready.';
            actions.append(link, ' ');
            if (requestedExport === state.id) link.click();
            requestedExport = null;
        } else if (phase === 'check' && ready) {
            try {
                const plan = await request('review');
                state.id = plan.id;
                summary(plan.compatibility);
                status.textContent = 'Restore the backup from ' + plan.compatibility.source_site + ' to ' + plan.destination +
                    '? This replaces the assistant data on this site. Newer documents, settings and locally recorded usage history will be lost. ' +
                    'Actual provider charges are unaffected. Research will stay paused.';
                button('Replace assistant data and restore', () => step('approve', {confirmation:'replace'}), true);
            } catch (failure) {
                state = await request('status');
                status.textContent = failure.message;
                button('Validate again', () => step('prepare'));
            }
        } else if (phase === 'install' && ready) {
            try {
                await request('finish');
                window.location.reload();
            } catch (failure) {
                state = await request('status');
                status.textContent = failure.message;
                if (state.phase === 'cleanup') button('Retry cleanup', () => step('cancel'));
                else {
                    if (state.phase === 'install') button('Resume restore', refresh);
                    if (state.can_review) button('Review again', () => step('prepare'));
                }
            }
        } else if (phase === 'upload') {
            status.textContent = 'Select the same ZIP to resume the upload.';
        } else {
            requestedExport = null;
            status.textContent = failureMessage(error, phase);
            button(phase === 'check' ? 'Validate again' : 'Retry',
                () => phase === 'export' || phase === 'capture' ? prepareExport() :
                    step(phase === 'install' ? 'resume' : 'prepare'));
        }
        if (!finished && (phase !== 'install' || state.can_review)) button('Cancel transfer', () => step('cancel'));
        if (actions.childElementCount && help) actions.append(help.content.cloneNode(true));
    }

    async function step(action, fields) {
        await request(action, fields);
        await refresh();
    }

    async function begin(direction) {
        state = await request('start', {direction});
        start.hidden = true;
        upload.hidden = true;
        actions.replaceChildren();
        review.hidden = true;
    }

    async function prepareExport() {
        status.textContent = 'Capturing the assistant…';
        const result = await request('prepare');
        requestedExport = result.id;
        await refresh();
    }

    exportButton.addEventListener('click', () => run(async () => {
        await begin('export');
        await prepareExport();
    }));
    upload.addEventListener('submit', event => event.preventDefault());
    archive.addEventListener('change', () => run(async () => {
        const file = archive.files[0];
        if (!file) return;
        upload.reset();
        if (!file.size || !Number.isSafeInteger(file.size)) throw new Error('Choose a readable assistant ZIP.');
        if (state.phase !== 'upload') await begin('import');
        for (let offset = 0; offset < file.size;) {
            status.textContent = 'Uploading ' + file.name + ' — ' + Math.floor(100 * offset / file.size) + '%';
            const reply = await request('chunk', {size:file.size, offset, chunk:file.slice(offset, offset+524288)});
            offset = reply.offset;
        }
        await step('prepare');
    }));
    const feedback = document.querySelector('[data-allocation-feedback]');
    const allocationForm = feedback?.closest('form');
    if (allocationForm) {
        const fields = allocationForm.elements;
        const output = allocationForm.querySelector('[data-allocation-preview]');
        const update = () => {
            fields.project.required = !!fields.allocation_kind.value;
            output.textContent = '';
            const money = /^([0-9]{1,7})(?:\.[0-9]{1,6})?$/;
            const tokens = /^[0-9]{1,13}$/;
            if (!fields.allocation_kind.value || !money.test(fields.allocation.value) ||
                !money.test(fields.other_cost.value) || !tokens.test(fields.other_tokens.value) ||
                (fields.total_tokens.value && !tokens.test(fields.total_tokens.value))) return;
            const shared = fields.allocation_kind.value === 'shared';
            const remaining = Math.max(0, Math.round(Number(fields.allocation.value)*1e6) -
                Math.round(Number(fields.other_cost.value)*1e6) - (shared ? Number(output.dataset.cost) : 0));
            output.textContent = 'Destination allocation: US$' + (remaining/1e6).toFixed(6);
            if (fields.total_tokens.value) {
                const available = Math.max(0, Number(fields.total_tokens.value) - Number(fields.other_tokens.value) -
                    (shared ? Number(output.dataset.tokens) : 0));
                output.textContent += ' and ' + available.toLocaleString() + ' tokens';
            }
        };
        allocationForm.addEventListener('input', update);
        update();
    }
    allocationForm?.addEventListener('submit', async event => {
        event.preventDefault();
        const values = new FormData(allocationForm);
        values.set('inline', '1');
        try {
            const reply = await (await fetch(allocationForm.getAttribute('action'), {method:'POST', body:values})).json();
            if (reply.success) { window.location.reload(); return; }
            feedback.textContent = reply.data.message;
            const field = allocationForm.elements.namedItem(reply.data.field);
            if (field) {
                field.setCustomValidity(reply.data.message);
                field.reportValidity();
                field.setCustomValidity('');
            }
        } catch { feedback.textContent = 'Could not confirm the allocation. Check the ledger before submitting again.'; }
    });
    run(refresh);
})();
