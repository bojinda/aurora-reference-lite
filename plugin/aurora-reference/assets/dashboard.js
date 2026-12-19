(function () {
    'use strict';
    const preferredMode = document.getElementById('aurora-research-default');
    const modeDescription = document.getElementById('aurora-research-default-description');
    if (preferredMode && modeDescription) {
        preferredMode.addEventListener('change', () => {
            modeDescription.textContent = preferredMode.selectedOptions[0].dataset.description;
        });
    }

    const actionMenus = [...document.querySelectorAll('.tcrc-row-actions')];
    function positionMenu(details) {
        const anchor = details.querySelector('summary').getBoundingClientRect();
        const menu = details.querySelector(':scope > div');
        const left = Math.max(8, Math.min(anchor.right - menu.offsetWidth, innerWidth - menu.offsetWidth - 8));
        const top = anchor.bottom + menu.offsetHeight + 8 <= innerHeight
            ? anchor.bottom : Math.max(8, anchor.top - menu.offsetHeight);
        menu.style.setProperty('--menu-left', left + 'px');
        menu.style.setProperty('--menu-top', top + 'px');
        menu.classList.add('is-positioned');
    }
    if (actionMenus.length) {
        for (const details of actionMenus) {
            details.addEventListener('toggle', () => {
                if (!details.open) return;
                for (const other of actionMenus) if (other !== details) other.open = false;
                positionMenu(details);
            });
            details.addEventListener('keydown', event => {
                if (event.key !== 'Escape' || !details.open) return;
                details.open = false;
                details.querySelector('summary').focus();
            });
        }
        document.addEventListener('click', event => {
            for (const details of actionMenus) if (details.open && !details.contains(event.target)) details.open = false;
        });
        const reposition = () => { for (const details of actionMenus) if (details.open) positionMenu(details); };
        window.addEventListener('scroll', reposition, true);
        window.addEventListener('resize', reposition);
    }
    // Same authenticated admin-post handler as the native forms. Retain only
    // the browser's current draft; no storage or automatic retry. An uncertain
    // result locks mutation forms until the administrator reloads saved state.
    const usageForms=Array.from(document.querySelectorAll('[data-tcrc-usage-form]'));
    if(usageForms.length&&typeof fetch==='function'&&typeof FormData==='function'){
        let busy=false,locked=false;
        const generic='The action was not confirmed. Refresh and reconcile saved settings before submitting again. Do not assume that no change occurred.';
        const reloadUrl=()=>{const url=new URL(window.location.href);url.searchParams.delete('usage_notice');return url;};
        for(const usage of usageForms){
            usage.addEventListener('submit',async event=>{
                event.preventDefault();
                if(busy||locked)return;
                const feedback=usage.querySelector('.tcrc-usage-feedback');
                const payload=new FormData(usage);
                const controls=usageForms.flatMap(f=>Array.from(f.elements)).filter(el=>!el.disabled);
                busy=true;controls.forEach(el=>{el.disabled=true;});
                feedback.hidden=true;feedback.textContent='';
                let message=generic;
                const abort=new AbortController();const timeout=setTimeout(()=>abort.abort(),35000);
                try{
                    // WordPress includes a hidden input named 'action'; named form controls
                    // shadow form.action. Read the actual HTML attribute, not the DOM property.
                    const action=usage.getAttribute('action');
                    if(!action)throw new Error('Missing form destination');
                    const destination=new URL(action,document.baseURI);
                    if(!['http:','https:'].includes(destination.protocol)||destination.username||destination.password||destination.hash)throw new Error('Unexpected form destination');
                    const response=await fetch(destination.href,{method:'POST',body:payload,headers:{Accept:'application/json'},mode:'same-origin',credentials:'same-origin',cache:'no-store',redirect:'error',signal:abort.signal});
                    const data=await response.json();
                    if(!data||typeof data.message!=='string'||data.message.length>4096)throw new Error('Unexpected response');
                    if(response.status===200&&data.outcome==='accepted'){
                        locked=true;
                        const url=reloadUrl();url.searchParams.set('usage_notice','saved');
                        window.location.replace(url.href);return;
                    }
                    if(response.status===422&&data.outcome==='rejected')message=data.message;
                    else if(response.status===409&&data.outcome==='reconcile'){locked=true;message=data.message;}
                    else throw new Error('Unexpected response');
                }catch(e){locked=true;message=generic;}
                finally{
                    clearTimeout(timeout);busy=false;
                    if(!locked)controls.forEach(el=>{el.disabled=false;});
                }
                feedback.textContent=message;
                if(locked){const link=document.createElement('a');link.href=reloadUrl().href;link.textContent='Reload saved settings';feedback.append(' ',link);}
                feedback.hidden=false;feedback.focus();
            });
        }
    }
}());
