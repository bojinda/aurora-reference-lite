# First-time setup

## Install or update

Use a single-site WordPress installation with HTTPS, PHP 8.2 or later and final CPython 3.12, 3.13 or 3.14 on Linux x86-64 with glibc 2.28 or later. Your host must let web PHP launch the local backend and provide owner-private storage outside all web roots. In WordPress administration open **Plugins → Add New Plugin → Upload Plugin**, select the release ZIP, and activate Aurora Reference. Confirm that outgoing HTTPS to the OpenAI API is available when you connect your project.

For an update, take a private backup and drain active work. Resolve pending accounting before switching releases. Install the matching ZIP and complete **Aurora Reference → Maintenance → Backend & updates**. Research stays paused until an administrator explicitly enables it. Use compatible matched recovery from Maintenance and keep the private backend and data together. See the [operator recovery procedure](operator-usage-recovery.md) for uncertain charges.

## Hosting and recovery details

On hosts with an account layout of `www/<site>/public_html`, Aurora can detect private storage. On other supported hosts, ask the hosting operator to create a short absolute directory path owned by the web PHP account with permissions `0700`, outside all served locations, and set `define('AURORA_REFERENCE_PRIVATE_PARENT', '/absolute/private/path');` in `wp-config.php`. Use a real path without symlinks and with simple ASCII directory names. The complete backend Unix socket path must fit within 107 bytes. Aurora looks for Python in `/usr/local/bin` and `/usr/bin`. The interpreter needs its standard library, SQLite and venv support. Installation requires no pip or compiler on the customer host. The private filesystem must support hard links, file and directory synchronization, and Linux atomic directory exchange on the workspace filesystem.

Before the first update from a private predecessor that lacks release fencing, stop its active requests, scheduled tasks and document worker before proceeding. For matched recovery, have the exact compatible predecessor ZIP ready. In **Maintenance → Backend & updates**, prepare recovery, then install that matching ZIP. Research access is suspended while the ZIP and private backend differ. Review usage and explicitly enable research when ready.

Export a private Lite backup from **Maintenance → Backup & migration** and store it securely. To restore, set up the matched backend, choose **Restore a Lite backup**, and select a trusted, compatible ZIP. Review the archive and confirm that it will replace this site’s assistant documents, indexes and settings. Newer application data, including locally recorded usage history, will be lost. Actual provider charges are unaffected. Pause research, finish outstanding work and resolve uncertain accounting before confirming. If an approved restore is interrupted, return to the same page and retry with the retained upload. Research stays paused. Complete accounting reconciliation, reconnect OpenAI and approve funding and activation separately. Keep your backup until you have verified publication, citations and usage.

The server keeps one temporary transfer. Download and retain the ZIP outside WordPress before starting another operation. A new valid transfer replaces the temporary download. Before switching releases, drain workers and finish or clear private transfers with their matched release. Verify a pending installation with that release before changing code. Have the operator inspect ambiguous private files offline and preserve a private copy before clearing anything.


The transfer uses the existing ZIP and manifest representation, including ZIP64 for larger files. Free space must cover the ZIP and private staging. Import also prepares a restore before it replaces live data. The ZIP directory is limited to 24 MiB and 30,000 entries, and the manifest to 16 MB. Each background transfer step has five minutes to complete. Earlier releases have smaller limits and may be unable to import a larger ZIP. The ZIP retains every verified historical file path, so unchanged files shared on disk can take more space in a downloaded archive.

A portable Lite archive does not include the website audience, website placement or installation-wide research mode. Archive restore resets those settings to their defaults. After a portable restore, review **Settings → Website assistant** and **Settings → Research modes** before enabling research or broader website access. A consistent restoration of the WordPress database and matching private workspace preserves the backed-up settings.

## Guided setup

Open **Aurora Reference** in WordPress administration. A fresh installation starts at Welcome. Use **Open setup guide** under **Maintenance → Backend & updates** to resume or review a setup. Existing sites keep their normal workspace. After installing an update, complete the matched backend update under Maintenance.

1. **Welcome** explains the private document library, source citations, and customer-paid OpenAI usage.
2. **Hosting** checks WordPress, HTTPS, PHP, process access and private storage. **Check hosting and set up** detects a supported final CPython 3.12, 3.13 or 3.14 on Linux x86-64 with glibc 2.28 or later and provisions the bundled dependencies. Ask the host to resolve any reported prerequisite before retrying.
3. **OpenAI** guides you through saving the project ID, saving its key and verifying the connection in one step. Verification sends no documents and does not issue a generation or embedding request. Use GPT-6.2 Sol when prompted. It generates the answers. If the connection reports missing models, check the project’s model access and key permissions, then verify again. [OpenAI project setup guide](https://help.openai.com/en/articles/9186755-managing-projects-in-the-api-platform) · [OpenAI API keys](https://platform.openai.com/api-keys)
4. **Spending** sets the monthly USD ceiling, an optional monthly token ceiling, and an optional site-wide daily question limit. Confirm the site-wide daily choice. If this replaces a predecessor policy, review the recorded restrictions and approve the replacement. Separately approve OpenAI charges within the saved limits. A zero dollar ceiling blocks paid work.
5. Open **Documents** and select a draft. Use **Passages** to browse individual passages or find text by wording or section number. Original PDF and Extracted text follow physical pages.
   - A flagged page can be blank, contain incidental text or contain text the extractor missed. Inspect the original page. Use **Add passage** to transcribe missing wording or **Edit passage wording** to correct it. Files that fail intake because they have no extractable text still require a searchable source.
   - Correct numbers only when necessary. Clear a number for unnumbered material. Split oversized passages before editing their wording. Choose a line boundary or use **Split long line**. Compare both passages before joining them. **Remove passage** removes selected wording from the searchable extraction. The original file stays intact.
   - Confirm the current draft at the bottom of the review, then publish. Approve the library index separately.
   - For a published edition, use **Edit passages**, then apply or cancel. If the library changes during an edit, restarting corrections discards unapplied changes. Pause research before applying a change and approve an updated index before separately resuming research. Use **Upload new edition** for a genuinely different source. Established passage relationships protect their wording and boundaries.
   - Pause research and finish outstanding work before deleting a published document. Aurora removes its stored copies, affected indexes and prepared server backups. Downloaded backups remain under your control.
6. **Ready** confirms that the workspace is configured and shows whether its library has a current index. You can open Research before adding a document. You can accept the existing provisional research instructions when no draft has been saved. To enable research you must first have a current index and review the maximum reservation. Enablement takes a separate action. Research sends the question and selected excerpts to your OpenAI project.

## Library indexing capacity

A new publication or correction must fit within 4,096 passages and 1,000,000 embedding tokens for a full rebuild. A document can contain up to 1,000 passages, and each individual excerpt must fit in 8,192 embedding tokens. Exact duplicate excerpts share embedding inputs. Token counts depend on the text. The publication check runs locally without contacting OpenAI. Indexing still requires separate approval and sufficient current spending allowance. A large build can take several minutes. The site needs enough private storage and memory for the new index, and the host must allow the detached document worker to finish. Provider rate limits and interruptions may stop the build. Review progress and accounting before retrying.

An update preserves earlier publications and their verified indexes. An older library that exceeds these limits may still have a valid index or enough reusable vectors for an existing rebuild. If historical text exceeds the full-build limit and its index becomes unavailable, reduce searchable text or delete unneeded documents before rebuilding. Permanent deletion remains available without provider credentials or paid inference.

## Research modes

Set the installation-wide mode in **Settings → Research modes**. **Fast** is the initial default. All new website questions use the saved mode. The administrator Research workspace starts with that setting and allows a different mode for one question. Private installations updating from the per-account preference start with **Fast** until an administrator saves a site-wide choice.

| Mode | When to choose it |
| --- | --- |
| Fast | Prioritizes response speed using fewer processing stages. |
| Evidence-first | Prioritizes relevant evidence without a final evidence-reduction pass. |
| Economy | Reduces unnecessary evidence to help lower AI usage costs, but may take longer. |

The three modes share the same answer model, reviewed excerpts, index, citation verification and spending limits. The selected mode determines the stages Aurora may reserve for the question. Actual charges depend on the stages run and provider usage.

Stages reflect the matched backend, verified provider settings, accounting and publication state. The guide calculates progress from saved configuration. A first-time setup stays available from the Aurora menu while you work through it. Reopening setup uses the same controls and leaves paid work subject to its existing approval steps. A pending index shown in the guide has already been authorized through the normal document workflow.

The accepted spending checkpoint remains a compatible matched upgrade and recovery target. Existing safeguards still govern older releases, preserved publication history, pending accounting and restored backups.

## Website placement and access

Open **Aurora Reference → Settings → Website assistant**. Choose no placement, a dedicated page, a floating widget, or both. For a dedicated page, add the WordPress **Shortcode** block and enter `[aurora_reference]`. The floating launcher is suppressed on that page. Administrators can always use the research workspace in WordPress administration.

Website access starts with administrators only. To allow signed-in WordPress users or everyone, review the published library, choose the audience in Settings and save. Every authorized user can research the full shared published library and reopen its citations and cited originals. They share this installation’s spending and query limits. Choose Everyone to let visitors ask without signing in. Automatic request protection is built in. Turn off placement or narrow the audience to withdraw access. Ending Everyone also invalidates existing visitor sessions and their protected citation links.

If your cache or CDN can serve a page before WordPress runs, bypass full-page caching for assistant pages and, when the widget is enabled, for the pages that show it. Exclude Aurora REST routes and signed-in pages, honor the plugin’s private no-store response headers and purge old cached pages after changing placement or access.

### Visitor privacy and request protection

With Everyone enabled, the assistant creates a secure, host-only cookie when a visitor opens it. The cookie expires after eight hours and isolates polling and citation access. Aurora does not create a WordPress account for visitors. A temporary pseudonymous subject identifier remains in accounting records as needed for settlement and recovery. Aurora checks the site's published scope and audience again before releasing answers or originals. A conversation remains in browser session storage unless the visitor clears or exports it.

An automatic one-minute request window limits new work from the same visitor session and network. Aurora derives a pseudonymous network key from the connection address supplied by the server and does not store the raw address in Aurora's throttle state. A hosting proxy may cause users to share a network counter. Configure the web server to supply trustworthy client addresses if it is behind a trusted proxy. Aurora does not read browser-supplied forwarding headers. The counters are stored in private temporary storage, expire after a minute, and are pruned by WordPress scheduling or the next admission. Normal host access logs and OpenAI API retention are separate. No CAPTCHA or external abuse service is used.

## Remove the assistant

Permanent removal supports only the assistant’s ordinary owner-private workspace. Mounts at or beneath the workspace, including bind-mounted directories or files, are unsupported. Removal checks device and owner and never follows symlinks. A bind mount on the same filesystem can pass device checks, so the host must keep mounted content outside the workspace.

Deactivation, updates and deletion through the WordPress Plugins screen preserve the assistant's saved application data and private backend.

For permanent removal, leave the plugin active. Pause research and finish queued or active work. Resolve outstanding accounting and finish any pending restore. In **Maintenance → Backend & updates**, choose **Permanently remove assistant data** and type **REMOVE ASSISTANT DATA**. Review the result before deactivating and deleting the plugin through WordPress. If any cleanup fails, leave the plugin installed, resolve the reported problem and retry. Downloaded ZIPs and provider-side API keys remain under the administrator's control.
