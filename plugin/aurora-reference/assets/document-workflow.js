(() => {
    const file = document.querySelector('#tcrc-document');
    const title = document.querySelector('#tcrc-title');
    if (file && title) {
        let generated = '';
        const encoder = new TextEncoder();
        file.addEventListener('change', () => {
            if (title.value && title.value !== generated) return;
            const stem = file.files[0]?.name.replace(/\.(?:pdf|txt|md)$/i, '').trim() ?? '';
            const characters = Array.from(stem).slice(0, 200);
            while (encoder.encode(characters.join('')).length > 200) characters.pop();
            generated = characters.join('').trim();
            title.value = generated;
        });
    }

    const extraction = document.querySelector('[data-extraction-progress]');
    if (extraction) {
        const checkExtraction = async () => {
            try {
                const response = await fetch(window.location.href, {cache: 'no-store'});
                if (!response.ok) throw new Error();
                const next = new DOMParser().parseFromString(await response.text(), 'text/html')
                    .querySelector('[data-extraction-progress]');
                if (next) {
                    extraction.textContent = next.textContent;
                    window.setTimeout(checkExtraction, 3500);
                } else {
                    window.location.reload();
                }
            } catch (_) {
                extraction.textContent = 'Cannot check extraction progress. Use Refresh extraction status to try again.';
            }
        };
        window.setTimeout(checkExtraction, 3500);
        return;
    }

    const progress = document.querySelector('[data-index-progress]');
    if (!progress) return;
    const status = document.querySelector('[data-index-status]');
    const url = new URL(progress.dataset.indexProgress);
    url.search = new URLSearchParams({
        action: 'tcrc_ca_embedding_index',
        _ajax_nonce: progress.dataset.nonce,
    });
    async function poll() {
        try {
            const response = await fetch(url, {cache: 'no-store'});
            const result = await response.json();
            if (!response.ok || !result.success) throw new Error();
            status.textContent = result.data.message;
            if (['queued', 'building'].includes(result.data.state)) {
                window.setTimeout(poll, 2000);
            } else {
                window.location.reload();
            }
        } catch (_) {
            status.textContent = 'Cannot check indexing progress. Use Refresh index status to try again.';
            progress.hidden = true;
        }
    }
    window.setTimeout(poll, 1500);
})();
