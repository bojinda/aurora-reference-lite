/* Context describes a question; authorization remains entirely on the server. */
(function () {
  'use strict';
  const relevantChoice='@relevant'; // Not a valid collection ID; never sent as one.
  const conversationKey='tcrc-ca-conversation-v1', messageLimit=40;
  let citationSequence=0;
  function removeHistory() { try { window.sessionStorage.removeItem(conversationKey); } catch (_) {} }
  function citationLabels(sources) {
    const multipleDocuments=new Set(sources.map(source=>source.document_id||source.revision_id)).size>1;
    const labels=sources.map(source=>{
      const printed=(source.printed_label||source.locator).trim();
      const pages=source.physical_pages||[];
      const pageLabel=pages.length?(pages.length===1?'p. ':'pp. ')+pages.join(', '):'';
      const locator=/^(?:document|(?:span|supplement|unassigned|context|passage|lines?)[-_]\d+(?:[-_].*)?)$/i.test(printed)?'':printed;
      const label=locator||pageLabel||source.title;
      return multipleDocuments&&label!==source.title?source.title+' · '+label:label;
    });
    const withLines=labels.map((label,i)=>labels.indexOf(label)===labels.lastIndexOf(label)?label:
      label+' · lines '+sources[i].line_start+'–'+sources[i].line_end);
    return withLines.map((label,i)=>withLines.indexOf(label)===withLines.lastIndexOf(label)?label:
      label+' · source '+(i+1));
  }
  // Indexed Ask and the knowledge HTTP endpoint serialize object keys differently.
  function sameCitationValue(expected, actual) {
    if(expected===actual)return true;
    if(!expected||!actual||typeof expected!=='object'||typeof actual!=='object')return false;
    if(Array.isArray(expected)||Array.isArray(actual)){
      return Array.isArray(expected)&&Array.isArray(actual)&&expected.length===actual.length&&
        expected.every((value,index)=>sameCitationValue(value,actual[index]));
    }
    const keys=Object.keys(expected);
    return keys.length===Object.keys(actual).length&&
      keys.every(key=>Object.hasOwn(actual,key)&&sameCitationValue(expected[key],actual[key]));
  }
  function sameCitationField(key, expected, actual) {
    if(key!=='heading_path')return sameCitationValue(expected,actual);
    // A saved answer can predate the enclosing headings now supplied by reopen.
    if(!Array.isArray(expected)||!Array.isArray(actual))return false;
    let matched=0;
    for(const heading of actual)if(sameCitationValue(expected[matched],heading))matched++;
    return matched===expected.length;
  }
  function originalLink(source) {
    if(!source.snapshot||typeof source.original_url!=='string')return null;
    try {
      const url=new URL(source.original_url);
      if(url.protocol!=='https:'||url.username||url.password||url.search||url.hash)return null;
      const pages=source.physical_pages;
      const pdf=/\.pdf$/i.test(url.pathname)||pages.length>0;
      if(Number.isInteger(pages[0])&&pages[0]>0)url.hash='page='+pages[0];
      return {url:url.href,label:pdf?'Open original PDF':'Open original document'};
    } catch (_) {return null;}
  }
  function markdownText(value) {
    return value.replace(/\r\n?/g,'\n').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;')
      .replace(/[\\`*_\[\]#!~|]/g,'\\$&').replace(/^([ \t]*)([-+=]+)/gm,'$1\\$2')
      .replace(/^([ \t]*\d+)([.)])(?=\s|$)/gm,'$1\\$2');
  }
  function serializeConversation(title, time, disclaimer, messages) {
    const lines=['# '+markdownText(title),'','Exported '+time.toISOString(),''];
    for(const message of messages){
      lines.push('## '+markdownText(message.label),'');
      if(message.collection)lines.push('Collection · '+markdownText(message.collection),'');
      if(message.context)lines.push(markdownText(message.context),'');
      if(message.terminology?.length){
        lines.push('Matched glossary','');
        for(const [term,meaning] of message.terminology)lines.push('- '+markdownText(term+' → '+meaning));
        lines.push('');
      }
      const labels=citationLabels(message.sources);
      const labelsById=new Map(message.sources.map((source,i)=>[source.citation_id,labels[i]]));
      for(const claim of message.claims){
        lines.push(markdownText(claim.text)+' '+claim.citations.map(id=>'['+markdownText(labelsById.get(id))+']').join(' '),'');
      }
      if(message.text)lines.push(markdownText(message.text),'');
      if(message.sources.length)lines.push('### Sources','');
      for(const [i,source] of message.sources.entries()){
        const label=labels[i], pages=source.physical_pages||[], original=originalLink(source);
        const details=[source.title!==label?source.title:null,
          pages.length?'PDF pages '+pages.join(', '):null,
          'Revision '+source.revision_id,source.as_of?'Published as of '+source.as_of:null].filter(Boolean);
        const link=original?' · ['+original.label+'](<'+original.url+'>)':'';
        lines.push('- **'+markdownText(label)+'** · '+details.map(markdownText).join(' · ')+link);
      }
      if(message.sources.length)lines.push('');
    }
    lines.push('---','',markdownText(disclaimer),'');
    return lines.join('\n');
  }
  async function request(url, nonce, body, signal, adminOverride) {
    const headers = {Accept: 'application/json'};
    if (nonce.startsWith('g.') || nonce === 'start') headers['X-Aurora-Guest'] = nonce;
    else headers['X-WP-Nonce'] = nonce;
    if (adminOverride) headers['X-Aurora-Research-Override'] = adminOverride;
    const options = {credentials: 'same-origin', cache: 'no-store', redirect: 'error', headers, signal};
    if (body !== undefined) { options.method = 'POST'; headers['Content-Type'] = 'application/json'; options.body = JSON.stringify(body); }
    const response = await fetch(url, options);
    if (!response.ok) {
      const error = new Error('Research request failed.');error.status=response.status;
      try {
        const data=await response.json();
        error.code=typeof data?.code==='string'?data.code:'';
        if(error.code==='tcrc_ca_research_question'&&typeof data.message==='string')error.message=data.message;
        error.conversationSession=data?.data?.conversation_session;
      } catch (_) {}
      throw error;
    }
    return response.json();
  }
  function init(root) {
    const form=root.querySelector('[data-form]'), status=root.querySelector('[data-status]'), agreement=root.querySelector('[data-agreement]'), question=root.querySelector('[data-question]'), transcript=root.querySelector('[data-transcript]'), send=root.querySelector('[data-send]'), clear=root.querySelector('[data-clear]');
    const save=root.querySelector('[data-save]'),title=root.dataset.title||'Knowledge Assistant';
    const docPrevious=root.querySelector('[data-doc-previous]'), docNext=root.querySelector('[data-doc-next]');
    const docStatus=root.querySelector('[data-doc-status]');
    let documentsPage=1, loadingDocuments=false;
    async function libraryPage(page) {
      if (loadingDocuments || !root.dataset.libraryDocuments) return;
      loadingDocuments=true;
      docPrevious.disabled=true; docNext.disabled=true;
      try {
        const url=new URL(root.dataset.libraryDocuments);
        url.searchParams.set('library_page', String(page));
        const data=await request(url, root.dataset.nonce);
        if (!Array.isArray(data.documents) || !Number.isInteger(data.total) || data.page_size!==20) throw new Error('Invalid library page');
        const rows=new Map();
        for (const row of data.documents) {
          if (typeof row.title!=='string' || !/^D-[a-f0-9]{32}$/.test(row.document)) continue;
          rows.set('document:'+row.document,row.title);
        }
        agreement.replaceChildren(makeOption(relevantChoice,'All relevant documents'),...Array.from(rows, ([id,title])=>makeOption(id,title)));
        documentsPage=page;
        docPrevious.hidden=page===1;
        docNext.hidden=page*data.page_size>=data.total;
        docStatus.textContent='';
      } catch (_) { docStatus.textContent='Document choices are unavailable. You can search the library.'; }
      finally { loadingDocuments=false;docPrevious.disabled=false;docNext.disabled=false; }
    }
    docPrevious.addEventListener('click',()=>libraryPage(documentsPage-1));
    docNext.addEventListener('click',()=>libraryPage(documentsPage+1));
    const querySummary=root.querySelector('[data-query-summary]');
    const availability=root.querySelector('[data-ca-availability]');
    function availabilityContent(kind) {
      if(kind!=='limit' && kind!=='unavailable')return null;
      return root.querySelector(`[data-ca-availability-message="${kind}"]`)?.content;
    }
    function setStatus(text, shownInConversation=false) {
      status.classList.toggle('tcrc-ca-visually-hidden',shownInConversation);
      status.textContent=text;
    }
    async function refreshQueryStatus() {
      if (!querySummary || !root.dataset.queryStatus) return;
      try {
        const value=await request(root.dataset.queryStatus,root.dataset.nonce);
        querySummary.textContent=value.review_required?'Daily policy needs administrator review.':
          (value.limit===null?`${value.used} today · No daily limit`:`${value.used} of ${value.limit} site queries today`);
      } catch (_) {
        querySummary.textContent='Daily usage unavailable.';
      }
    }
    const dateField=root.querySelector('[data-context-date-field]'),
      dateLabel=root.querySelector('[data-context-date-label]'), date=root.querySelector('[data-context-date]');
    let controller=null, busy=false, generation=0, schema=null, stale=false, blockedMessage='', collectionIds=new Set();
    const citationRequests=new Set();
    const messages=new WeakMap();
    let historyBinding=null, readOnly=false;
    function displayedMessages(){return Array.from(transcript.children,node=>messages.get(node)).filter(Boolean);}
    function updateSave(){save.disabled=!displayedMessages().some(message=>message.kind==='user');}
    function saveHistory() {
      if(!historyBinding)return;
      try {
        const items=displayedMessages().map(message=>{
          if(message.kind==='assistant pending')return {...message,kind:'assistant notice',
            text:'This request was interrupted in this tab. It may have counted toward site usage.'};
          return {...message,sources:message.sources.map(({excerpt,...source})=>source)};
        });
        window.sessionStorage.setItem(conversationKey,JSON.stringify({binding:historyBinding,messages:items}));
      } catch (_) { removeHistory(); }
    }
    function restoreHistory() {
      try {
        const saved=JSON.parse(window.sessionStorage.getItem(conversationKey));
        if(!saved)return false;
        if(!historyBinding||saved.binding!==historyBinding||!Array.isArray(saved.messages)||saved.messages.length>messageLimit)
          throw new Error('Conversation unavailable');
        for(const message of saved.messages){
          if(!message||!['user','assistant','assistant notice'].includes(message.kind)||
             typeof message.label!=='string'||typeof message.text!=='string'||typeof message.context!=='string'||
             !Array.isArray(message.sources)||!message.sources.every(source=>source&&/^[a-f0-9]{64}$/.test(source.snapshot)&&
               /^[a-f0-9]{64}$/.test(source.seal)&&Array.isArray(source.physical_pages))||!Array.isArray(message.claims))throw new Error('Invalid conversation');
          renderMessage(message);
        }
        return saved.messages.length>0;
      } catch (_) { removeHistory();reset();return false; }
    }
    function cancelCitations(){citationRequests.forEach(c=>c.abort());citationRequests.clear();}
    function reset() { cancelCitations();transcript.replaceChildren(); question.value='';updateSave(); }
    function resetContext() { date.value=''; }
    function unavailable(text, kind='unavailable') {
      const content=availabilityContent(kind);
      if (!form.hidden) {
        // Keep the conversation open when access is revoked during a request.
        transcript.querySelector('.assistant.pending')?.remove();
        stale=true;blockedMessage=text;
        send.disabled=true;setStatus(blockedMessage);
        return;
      }
      if (content && availability) {
        availability.replaceChildren(content.cloneNode(true));
        availability.hidden=false;
        availability.querySelector('p').textContent=text;
        setStatus(text,true);
      } else setStatus(text);
    }
    function cancel() { cancelCitations();generation++;if(controller) controller.abort();controller=null;busy=false;send.disabled=stale||readOnly;clear.disabled=false; }
    function block(text) { stale=true;blockedMessage=text;send.disabled=true;setStatus(text,true); }
    function addMessage(kind, label, text, contextText, sources=[], submitted=null, replace=null, claims=[]) {
      const collection=submitted?.agreement?Array.from(agreement.options).find(option=>option.value===submitted.agreement)?.textContent:null;
      return renderMessage({kind,label,text,collection,context:contextText,sources,submitted,claims},replace);
    }
    function renderMessage(message, replace=null) {
      const {kind,label,text,context:contextText,sources,submitted,claims}=message;
      const div=document.createElement('div'); div.className='tcrc-ca-message '+kind;
      const strong=document.createElement('strong');strong.textContent=label;
      const p=document.createElement('p');p.textContent=text;
      div.append(strong);
      const labels=citationLabels(sources),sourceViews=new Map();
      messages.set(div,message);
      sources.forEach((source,i)=>{
        const label=labels[i];
        const original=originalLink(source);
        const detail=document.createElement('details');detail.className='tcrc-ca-evidence';
        detail.id='tcrc-ca-citation-'+(++citationSequence);
        const summary=document.createElement('summary');summary.textContent=label===source.title||label.startsWith(source.title+' · ')?label:source.title+' · '+label;
        const quote=document.createElement('p');quote.className='tcrc-ca-excerpt';quote.setAttribute('aria-live','polite');
        const meta=document.createElement('p');meta.className='tcrc-ca-message-context';meta.textContent='Published · '+source.as_of+(source.physical_pages.length?' · PDF pages '+source.physical_pages.join(', '):'');
        const headings=document.createElement('p');headings.className='tcrc-ca-message-context';
        const originalAnchor=document.createElement('a');
        originalAnchor.hidden=true;
        if(original){
          originalAnchor.href=original.url;originalAnchor.textContent=original.label;
          originalAnchor.target='_blank';originalAnchor.rel='noopener noreferrer';originalAnchor.hidden=true;
        }
        let active=null;
        detail.addEventListener('toggle',async()=>{
          if(active){active.abort();citationRequests.delete(active);active=null;}
          quote.textContent='';
          headings.replaceChildren();
          originalAnchor.hidden=true;
          if(!detail.open||!detail.isConnected||form.hidden||stale||!submitted)return;
          const current=new AbortController();active=current;citationRequests.add(current);
          quote.textContent='Verifying source…';
          try{
            const citation={...submitted,citation_id:source.citation_id,snapshot:source.snapshot,as_of:source.as_of,seal:source.seal};
            const data=await request(root.dataset.citation,root.dataset.nonce,citation,current.signal);
            if(current.signal.aborted||active!==current||!detail.isConnected||!detail.open||form.hidden||stale)return;
            const e=data&&data.evidence;
            if(!e||data.collection!==submitted.agreement||data.as_of!==source.as_of||data.snapshot!==source.snapshot||!Object.keys(source).filter(k=>!['snapshot','as_of','seal','original_url'].includes(k)).every(k=>sameCitationField(k,source[k],e[k])))throw new Error('Source revision mismatch');
            quote.textContent=e.excerpt;
            const pdfLink=(link,page)=>{
              link.href=root.dataset.citationPdf+'#page='+page;
              link.onclick=event=>{
                event.preventDefault();
                const download=document.createElement('form');
                download.method='POST';download.action=link.href;download.target='_blank';
                download.setAttribute('rel','noopener');
                for(const [name,value] of Object.entries({action:'tcrc_ca_published_pdf',_wpnonce:root.dataset.nonce,citation:JSON.stringify(citation)})){
                  const input=document.createElement('input');
                  input.type='hidden';input.name=name;input.value=value;download.append(input);
                }
                document.body.append(download);
                download.submit();download.remove();
              };
            };
            const privatePdf=source.snapshot&&root.dataset.citationPdf&&e.physical_pages.length;
            if(privatePdf){
              pdfLink(originalAnchor,e.physical_pages[0]);originalAnchor.textContent='Open original PDF page '+e.physical_pages[0];
              originalAnchor.hidden=false;
            }
            (e.heading_path||[]).forEach((heading,index)=>{
              if(index)headings.append(' › ');
              if(original&&source.original_url===e.original_url&&heading.physical_pages.length){
                const link=document.createElement('a');
                const url=new URL(original.url);url.hash='page='+heading.physical_pages[0];
                link.href=url.href;link.textContent=heading.text;
                link.target='_blank';link.rel='noopener noreferrer';
                headings.append(link);
              }else if(privatePdf&&heading.physical_pages.length){
                const link=document.createElement('a');link.textContent=heading.text;
                pdfLink(link,heading.physical_pages[0]);headings.append(link);
              }else headings.append(heading.text);
            });
            if(original&&source.original_url===e.original_url)originalAnchor.hidden=false;
          }catch(e){
            if(current.signal.aborted||active!==current||!detail.isConnected||!detail.open)return;
            if(e.status===401||e.status===403){removeHistory();cancel();unavailable('Access is no longer available. Open the assistant again or contact an administrator.');}
            else if(e.status===409){
              // Source verification can become stale while a separate metered question is running.
              const uncertain=busy;
              removeHistory();cancel();reset();
              block(uncertain?'Research settings changed while the request was running. It may have counted toward site usage. Contact an administrator before submitting it again.':'Research settings changed. Refresh this page before asking again.');
              addMessage('assistant notice',(root.dataset.title||'Knowledge Assistant')+' · Request status',blockedMessage);
            }
            else quote.textContent=e.status===404?'This exact source is no longer available.':'Unable to verify this source. Close and reopen to retry.';
          }finally{citationRequests.delete(current);if(active===current)active=null;}
        });
        detail.append(summary,headings,quote,meta);if(original||root.dataset.citationPdf)detail.append(originalAnchor);
        sourceViews.set(source.citation_id,{label,detail,summary});
      });
      claims.forEach(claim=>{
        const line=document.createElement('p');line.textContent=claim.text;
        claim.citations.forEach(id=>{
          const {label,detail,summary}=sourceViews.get(id);
          const link=document.createElement('a');link.href='#'+detail.id;link.textContent='['+label+']';
          link.addEventListener('click',event=>{
            event.preventDefault();detail.open=true;summary.focus();
          });
          line.append(' ',link);
        });
        div.append(line);
      });
      if(text)div.append(p);
      if(contextText){const note=document.createElement('p');note.className='tcrc-ca-message-context';note.textContent=contextText;div.append(note);}
      sourceViews.forEach(({detail})=>div.append(detail));
      if(replace&&replace.isConnected)replace.replaceWith(div);else transcript.append(div);
      while(transcript.children.length>messageLimit) transcript.firstElementChild.remove();transcript.scrollTop=transcript.scrollHeight;
      updateSave();
      return div;
    }
    function makeOption(id,label) { const option=document.createElement('option');option.value=id;option.textContent=label;return option; }
    function validContextSchema(value) {
      return !!value && typeof value.revision==='string' && /^[a-f0-9]{64}$/.test(value.revision) &&
        typeof value.date_label==='string';
    }
    function checkSession(data) {
      if(!data||data.provider!=='openai'||data.live_research!==true||!Array.isArray(data.modes)||
        data.modes.length!==1||data.modes[0]!=='standard'||!Array.isArray(data.agreements)||
        data.agreements.length===0||!data.agreements.every(a=>a&&typeof a.id==='string'&&typeof a.label==='string')||
        !validContextSchema(data.context_schema))throw new Error('Invalid session');
    }
    function selectedContext() {
      return {revision:schema.revision,selections:[],date:date.value};
    }
    function describeContext(context) {
      return context.date ? schema.date_label+' · '+context.date : '';
    }
    function renderContext(value) {
      schema=value;
      dateField.hidden=false;
      dateLabel.textContent=value.date_label;
      resetContext();
    }
    function sameContext(actual, expected) {
      return !!actual && actual.revision===expected.revision && actual.date===expected.date &&
        Array.isArray(actual.selections) && actual.selections.length===0;
    }
    async function load() {
      cancel();reset();resetContext();schema=null;historyBinding=null;readOnly=false;stale=false;blockedMessage='';send.disabled=false;form.hidden=true;setStatus('Checking research access…');
      if(availability)availability.hidden=true;
      const version=generation;controller=new AbortController();
      try {
        if (root.dataset.guestSession) {
          const session = await request(root.dataset.guestSession, 'start', {}, controller.signal);
          if (typeof session.nonce !== 'string' || !/^g\.[0-9a-f]{64}$/.test(session.nonce)) throw new Error('Invalid guest session');
          root.dataset.nonce = session.nonce;
        }
        let data, availabilityKind;
        try {
          data=await request(root.dataset.session,root.dataset.nonce,undefined,controller.signal,root.dataset.adminOverride);
        } catch(e) {
          if(!e.conversationSession||![429,503].includes(e.status))throw e;
          data=e.conversationSession;
          availabilityKind=e.status===429?'limit':'unavailable';
        }
        if(version!==generation)return;
        checkSession(data);
        collectionIds=new Set(data.agreements.map(a=>a.id));
        if(!root.dataset.research||!root.dataset.researchPoll||!root.dataset.citation)throw new Error('Missing research endpoint');
        libraryPage(1);
        renderContext(data.context_schema);
        historyBinding=typeof data.conversation_binding==='string'&&/^[a-f0-9]{64}$/.test(data.conversation_binding)?data.conversation_binding:null;
        const restored=restoreHistory();
        if(availabilityKind){
          unavailable(data.research_issue || (availabilityKind==='limit'?'Research limit reached.':'Research is currently unavailable.'),availabilityKind);
          if(!restored)return;
          readOnly=true;send.disabled=true;
        }else setStatus('');
        form.hidden=false;
        refreshQueryStatus();
      } catch(e) {
        if(version!==generation)return;
        if(e.status===401||e.status===403)removeHistory();
        if(e.code==='tcrc_ca_research_limit')unavailable('Research limit reached.','limit');
        else unavailable(e.status===401||e.status===403?'Research access is unavailable. Open the assistant again or contact an administrator.':'Unable to verify research settings. Refresh this page to retry.');
      } finally {if(version===generation)controller=null;}
    }
    save.addEventListener('click',()=>{
      const conversation=displayedMessages();
      if(!conversation.some(message=>message.kind==='user'))return;
      const now=new Date();
      const markdown=serializeConversation(title,now,root.querySelector('[data-disclaimer]').textContent,conversation);
      const name=title.normalize('NFKD').replace(/[^a-z0-9]+/gi,'-').replace(/^-+|-+$/g,'').slice(0,64).toLowerCase()||'research';
      const url=URL.createObjectURL(new Blob([markdown],{type:'text/markdown;charset=utf-8'}));
      const link=document.createElement('a');link.href=url;link.download=name+'-conversation-'+now.toISOString().slice(0,19).replace(/:/g,'-')+'Z.md';
      link.hidden=true;root.append(link);link.click();link.remove();
      setTimeout(()=>URL.revokeObjectURL(url),1000);
    });
    clear.addEventListener('click',()=>{
      // Clearing the transcript cannot cancel a request that may already be counted.
      if(busy)return;
      removeHistory();cancel();reset();
      if(readOnly){form.hidden=true;return;}
      if(stale){setStatus(blockedMessage||'Research settings changed. Refresh this page before asking again.',true);addMessage('assistant notice',(root.dataset.title||'Knowledge Assistant')+' · Request status',status.textContent);}
      else setStatus('');
      question.focus();
    });
    form.addEventListener('submit',async event=>{
      event.preventDefault();if(busy||stale||readOnly||form.hidden)return;
      const text=question.value.trim();if(!text){question.focus();return;}
      if(new TextEncoder().encode(text).length>4000){setStatus('Please shorten the question (4,000 UTF-8 bytes maximum).');return;}
      const sourceScope=agreement.value===relevantChoice?'relevant':agreement.value;
      const mode=form.querySelector('input[name="research_mode"]:checked');
      const payload={mode:'standard',source_scope:sourceScope,question:text,context:selectedContext()};
      if(root.dataset.adminOverride){
        if(!mode){setStatus('Choose a research mode.');return;}
        payload.research_mode=mode.value;
      }
      try{payload.request_id=Array.from(crypto.getRandomValues(new Uint8Array(16)),v=>v.toString(16).padStart(2,'0')).join('');}catch(_){setStatus('Unable to prepare a safe request. Refresh this page.');return;}
      const label=agreement.options[agreement.selectedIndex].textContent;
      // Snapshot the submitted context, even if controls change during the request.
      const contextText=describeContext(payload.context);
      addMessage('user','You · '+label,text,contextText);question.value='';
      const version=++generation;busy=true;send.disabled=true;clear.disabled=true;setStatus('Finding evidence and preparing your answer…',true);controller=new AbortController();
      const pending=addMessage('assistant pending',(root.dataset.title||'Knowledge Assistant')+' · Request status',status.textContent,contextText);
      pending.setAttribute('aria-busy','true');
      saveHistory();
      try {
        const signal=controller.signal;
        let data=await request(root.dataset.research,root.dataset.nonce,payload,signal,root.dataset.adminOverride);
        if(data?.status==='pending'){
          const handle=data.poll_handle;
          if(typeof handle!=='string'||!/^[a-f0-9]{32}\.[0-9]{1,16}\.[a-f0-9]{64}$/.test(handle))throw new Error('Invalid research handle');
          while(data?.status==='pending'){
            if(data.poll_handle!==handle)throw new Error('Research operation changed');
            await new Promise(resolve=>setTimeout(resolve,750));
            if(signal.aborted||version!==generation)return;
            data=await request(root.dataset.researchPoll,root.dataset.nonce,{poll_handle:handle},signal);
          }
        }
        if(version!==generation)return;
        if(!data||data.schema!==1||data.provider!=='openai'||data.request_id!==payload.request_id||data.mode!=='standard'||!['fast','evidence-first','economy'].includes(data.research_mode)||(mode&&data.research_mode!==mode.value)||(data.source_scope!==sourceScope||data.agreement!==null)||!sameContext(data.context,payload.context)||typeof data.message!=='string'||!Array.isArray(data.claims)||data.claims.length>12||!Array.isArray(data.sources)||data.sources.length>32)throw new Error('Invalid live response');
        const sourceIds=new Set();
        for(const source of data.sources){
          if(!source||typeof source.citation_id!=='string'||sourceIds.has(source.citation_id)||typeof source.title!=='string'||typeof source.locator!=='string'||typeof source.revision_id!=='string'||typeof source.excerpt!=='string'||!Number.isInteger(source.line_start)||!Number.isInteger(source.line_end)||source.line_start<1||source.line_end<source.line_start)throw new Error('Invalid cited source');
          if(!/^[a-f0-9]{64}$/.test(source.snapshot)||!/^[a-f0-9]{64}$/.test(source.seal)||
            !/^\d{4}-\d{2}-\d{2}$/.test(source.as_of)||!Array.isArray(source.physical_pages))throw new Error('Invalid publication citation');
          sourceIds.add(source.citation_id);
        }
        if(data.status==='answer'){
          if(data.usage!=='settled'||!collectionIds.has(data.resolved_collection)||!data.sources.length||!data.claims.length)throw new Error('Invalid answer');
          const cited=new Set();
          for(const claim of data.claims){
            if(!claim||Object.keys(claim).length!==2||typeof claim.text!=='string'||!claim.text.trim()||Array.from(claim.text).length>4000||!Array.isArray(claim.citations)||!claim.citations.length||new Set(claim.citations).size!==claim.citations.length||!claim.citations.every(id=>sourceIds.has(id)))throw new Error('Invalid cited claim');
            claim.citations.forEach(id=>cited.add(id));
          }
          if(cited.size!==sourceIds.size)throw new Error('Uncited source');
        }else{
          if(data.claims.length||data.sources.length||data.resolved_collection!==null)throw new Error('Unexpected answer data');
          if(['clarification_required','no_match','unresolved_reference','refused','scope_too_broad'].includes(data.status)){if(data.usage!=='free')throw new Error('Invalid free outcome');}
          else if(data.status==='insufficient_evidence'){if(data.usage!=='settled')throw new Error('Invalid model refusal');}
          else if(['withheld','reconcile','unconfirmed'].includes(data.status)){
            if(data.usage!=='unconfirmed'&&!(data.status==='withheld'&&data.usage==='settled'))throw new Error('Invalid undisclosed outcome');
          }
          else throw new Error('Invalid outcome');
        }
        const usageNote=data.usage==='free'?'No query counted.':data.usage==='settled'?'This request counted toward site usage.':'Request usage needs review.';
        const answerNode=addMessage('assistant'+(data.status==='answer'?'':' notice'),(root.dataset.title||'Knowledge Assistant')+(mode?' · '+mode.dataset.modeLabel:''),data.message+' '+usageNote,contextText,data.sources,{mode:'standard',agreement:data.resolved_collection,context:data.context},pending,data.claims);
        if(data.status==='refused'){
          const message=availabilityContent(data.availability)?.querySelector('p');
          if(message?.textContent===data.message){
            const copy=message.cloneNode(true);
            copy.append(' '+usageNote);
            answerNode.querySelector('p').replaceWith(copy);
          }
        }
        const message=messages.get(answerNode);
        message.context=describeContext(data.context);
        message.terminology=Object.entries(data.terminology||{});
        if(data.usage==='unconfirmed')block(data.message);
        else {setStatus(data.status==='answer'?'':data.message,data.status!=='answer');if(data.status==='refused')question.value=text;}
        if(data.usage==='settled')refreshQueryStatus();
      } catch(e) {
        if(version!==generation)return;
        if(e.status===401||e.status===403){historyBinding=null;removeHistory();unavailable('Access is no longer available. Open the assistant again or contact an administrator.');}
        else {
          question.value=text;
          if(e.status===400&&e.code==='tcrc_ca_research_question')setStatus(e.message,true);
          else {
            const free=e.status===400||(e.status===409&&e.code==='tcrc_ca_context_changed')||(e.status===503&&['tcrc_ca_evidence_unavailable','tcrc_ca_research_unavailable'].includes(e.code));
            if(!free)block('The request outcome could not be confirmed. It may have counted toward site usage. Contact an administrator before submitting it again.');
            else if(e.status===409)block('Research settings changed. Refresh this page before asking again.');
            else setStatus(e.status===400?'The question or context was not accepted. Review your selections and try again.':'Research is temporarily unavailable. Please try again later.',true);
          }
          addMessage('assistant notice',(root.dataset.title||'Knowledge Assistant')+' · Request status',status.textContent,contextText,[],null,pending);
        }
      } finally {if(version===generation){saveHistory();busy=false;send.disabled=stale;clear.disabled=false;controller=null;}}
    });
    window.addEventListener('pagehide',()=>{cancel();reset();resetContext();form.hidden=true;});
    window.addEventListener('pageshow',event=>{if(event.persisted)load();});
    const settings = root.querySelector('[data-ca-settings]');
    const options = root.querySelector('[data-ca-options]');
    settings?.addEventListener('click', () => {
        options.hidden = !options.hidden;
        settings.setAttribute('aria-expanded', String(!options.hidden));
        if (!options.hidden) agreement.focus();
    });
    options?.addEventListener('keydown', event => {
        if (event.key !== 'Escape') return;
        event.stopPropagation();
        options.hidden = true;
        settings.setAttribute('aria-expanded', 'false');
        settings.focus();
    });
    load();
  }
  document.querySelectorAll('[data-tcrc-ca], [data-ca-website-panel]').forEach(root => {
    const research = root.hasAttribute('data-tcrc-ca');
    const floating = root.closest('[data-ca-floating]');
    if (!floating) { if (research) init(root); return; }
    const launcher = floating.querySelector('[data-ca-launch]');
    const close = root.querySelector('[data-ca-minimize]');
    let initialized = false;
    function toggle(open) {
      root.hidden = !open;
      launcher.setAttribute('aria-expanded', String(open));
      if (open && research && !initialized) { init(root); initialized = true; }
      (open ? close : launcher).focus();
    }
    launcher.addEventListener('click', () => toggle(root.hidden));
    close.addEventListener('click', () => toggle(false));
    root.addEventListener('keydown', event => {
      if (event.key !== 'Escape' || event.defaultPrevented || root.querySelector('dialog[open]')) return;
      if (root.querySelector('[data-setting-help][aria-expanded="true"]')) return;
      toggle(false);
    });
    floating.hidden = false;
  });
})();
