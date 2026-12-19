(() => {
    const review = document.querySelector('[data-document-review-tree]');
    if (review) {
        const data = JSON.parse(review.querySelector('textarea').value);
        const children = new Map();
        for (const [key, title, parts, path, page, index] of data.rows) {
            let branch = children;
            for (const [id, label] of path) {
                if (!branch.has(id)) branch.set(id,{label, children:new Map()});
                branch = branch.get(id).children;
            }
            branch.set(key,{label:title, parts, page, index});
        }
        const append = (parent, nodes) => {
            const list = parent.appendChild(document.createElement('ul'));
            for (const node of nodes.values()) {
                const item = list.appendChild(document.createElement('li'));
                if (node.children) {
                    const details = item.appendChild(document.createElement('details'));
                    details.open = true;
                    details.appendChild(document.createElement('summary')).textContent = node.label;
                    append(details,node.children);
                } else {
                    const link = item.appendChild(document.createElement('a'));
                    const url = new URL(review.dataset.documentReviewTree);
                    url.searchParams.set('physical_page',node.page);
                    url.searchParams.set('view','passages');
                    url.searchParams.set('review_passage',node.index);
                    if (data.offset !== undefined) url.searchParams.set('review_offset',data.offset);
                    url.hash = 'tcrc-review-passage-' + node.index;
                    link.href = url.href;
                    link.textContent = node.label + (node.parts > 1 ? ' · ' + node.parts + ' parts' : '');
                }
            }
        };
        append(review.querySelector('[data-document-review-links]'),children);
    }

})();
