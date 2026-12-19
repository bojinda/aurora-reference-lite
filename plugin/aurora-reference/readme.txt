=== Aurora Reference Lite ===
Contributors: aurorahomesystems
Tags: document research, citations, document library, openai
Requires at least: 6.5
Tested up to: 7.2
Requires PHP: 8.2
Stable tag: 0.9.30
License: GPL-3.0-or-later
License URI: https://www.gnu.org/licenses/gpl-3.0.html

Research your private document library in WordPress and check the original source behind each citation.

== Description ==

Aurora Reference Lite gives WordPress sites one administrator-managed document library for PDF, TXT and Markdown files. Review and publish documents, manage dated editions, and ask questions across the library or within a selected document. Open the protected passage behind each citation to check the answer against the applicable edition.

Administrators set one research mode for the website assistant in Settings → Research modes. The administrator Research workspace also allows a per-question choice.

* **Fast** prioritizes response speed using fewer processing stages. This is the initial default.
* **Evidence-first** prioritizes relevant evidence without a final evidence-reduction pass.
* **Economy** reduces unnecessary evidence to help lower AI usage costs, but may take longer.

Add the assistant to a page with the `[aurora_reference]` shortcode or enable a floating widget. Website placement is off initially. Choose administrators, signed-in WordPress users or everyone. Everyone includes visitors without an account and enables automatic local request protection. The chosen audience can read the shared published library and cited originals. Broader access requires explicit approval.

All three modes use the same answer model and citation safeguards. Use the Usage screen to monitor recorded costs and set monthly spending and token ceilings and an optional site-wide daily question limit.

== Installation ==

1. Use a single-site WordPress installation over HTTPS with PHP 8.2 or later. Use Linux x86-64 with glibc 2.28 or later and final CPython 3.12, 3.13 or 3.14. Web PHP needs permission to launch the local backend, and Aurora needs owner-private storage outside all web roots. The private filesystem must support hard links, file and directory synchronization, and Linux atomic directory exchange.
2. Aurora can detect private storage on hosts with a `www/<site>/public_html` layout. On other supported hosts, create a short absolute directory outside all served locations. It must be owned by the web PHP account, have permissions `0700`, use simple ASCII names and contain no symlink path components. Add `define('AURORA_REFERENCE_PRIVATE_PARENT', '/absolute/private/path');` in `wp-config.php`. The complete backend Unix socket path must fit within 107 bytes.
3. In WordPress administration, install and activate the matched ZIP under **Plugins → Add New Plugin → Upload Plugin**. Open Aurora Reference and follow the guided setup. Hosting setup verifies and installs the bundled dependencies into the private runtime using the host's existing Python interpreter.
4. Connect your own OpenAI API project and authorize spending separately. If connection verification reports missing models, check the project’s model access and your API key permissions in OpenAI, then verify again. Upload and review documents before publishing. Review the indexing estimate and approve the build before enabling research.
5. For an existing site, follow **Aurora Reference → Maintenance → Backend & updates** to complete the matched backend update. Drain outstanding work and complete any required accounting reconciliation before switching. The new application requires explicit research enablement.

== External services ==

Aurora uses the OpenAI API at api.openai.com. When an administrator verifies a connection, Aurora uses the configured API credential and project ID for a model-list request. An approved index build sends published excerpts requiring new embeddings. An approved index can run later through the scheduled document worker. A paid question can send query input for embeddings, then question context, selected excerpts, headings, source identifiers, research dates and applicable administrator instructions for evidence selection or answer generation. Aurora sends model inputs to the provider’s token-counting endpoint before the corresponding generation stages. Model-list verification does not test permission to call the generation or embedding endpoints. The document originals, review and publication remain in your WordPress installation. Reading an existing citation, viewing usage and calculating an indexing estimate do not issue paid provider requests.

You supply the OpenAI project and key. OpenAI bills the project directly. The Aurora limits apply to this installation's requests and the Usage page reports its own accounting records.

* [OpenAI API terms](https://openai.com/policies/business-terms/)
* [OpenAI privacy policy](https://openai.com/policies/privacy-policy/)
* [OpenAI API data handling](https://platform.openai.com/docs/guides/your-data)
* [OpenAI API pricing](https://developers.openai.com/api/docs/pricing)

== Visitor privacy ==

Site administrators can review suggested text in the WordPress Privacy Policy Guide. If Everyone is enabled, the assistant issues a secure eight-hour cookie to isolate the visitor’s requests and citations. It uses short-lived pseudonymous network and session counters to limit bursts locally. Aurora does not record raw IP addresses in those counters. The counters expire after one minute and are removed by WordPress scheduling or later admission. A temporary pseudonymous subject identifier is retained in the site’s accounting records for settlement and recovery. Conversation history remains in browser session storage. OpenAI receives the same approved research data described above.

== Frequently Asked Questions ==

= Who can open the library and run research? =
Administrators manage the library. The configured website audience can research the shared published library and open its citations and cited originals. Website users share the installation’s query and spending limits.

= How can I check an answer? =
Open the cited passage and compare it with the protected original. To ask about an earlier edition, specify the applicable date.

= Can I pause research? =
Use Settings to pause research. After an uncertain charge, review Aurora's Usage screen and the OpenAI project records before re-enabling research.

= How do I manage documents after upload? =
Open **Passages** to browse by passage number or find wording across the document. Correct wording, transcribe missed text from a flagged page or remove selected text from the searchable extraction. The original file stays intact. Review flagged pages, then confirm the current draft and publish. Use **Edit passages** on a published document to prepare corrections to the same edition. After applying a change, review and approve a new index before enabling research. Use **Upload new edition** for a different source. Pause research before permanent deletion.

= What if an approved index stays queued? =
Use **Start queued work** in the Documents or setup screen. This starts the existing queued job. Review Usage and the displayed status before approving another job.

= How large can the library and backup be? =
A new publication supports up to 4,096 passages and 1,000,000 embedding tokens for a full rebuild, counting duplicate excerpts once. Each document supports up to 1,000 passages. Indexing still requires a separate approval and enough spending allowance. Existing published libraries and indexes remain in place when you update. Larger builds can take several minutes, depending on the host and your OpenAI project limits.

Backup & migration exports a ZIP for you to download and imports a compatible ZIP for overwrite restore. Transfers need free private disk space and must complete each processing step within five minutes. The reader supports up to 30,000 entries, a 24 MiB ZIP directory and a 16 MB manifest. Older releases may be unable to open larger ZIPs. Keep downloaded copies under your own control.

= How do I remove all assistant data? =
Ordinary deactivation and deletion leave the private backend and saved assistant data on the host. For permanent removal, keep the plugin active, pause research, finish outstanding work and resolve any pending accounting or restore. Use **Maintenance → Backend & updates → Permanently remove assistant data**, confirm removal, and then deactivate and delete the plugin in WordPress.

== Source and build instructions ==

The [Aurora Reference Lite source repository](https://github.com/bojinda/aurora-reference-lite) contains the editable plugin and backend source. See the [0.9.30 build instructions](https://github.com/bojinda/aurora-reference-lite/blob/v0.9.30/BUILD.md) and the [versioned source archive and SHA-256 checksums](https://github.com/bojinda/aurora-reference-lite/releases/tag/v0.9.30). See the [full installation and removal guide](https://github.com/bojinda/aurora-reference-lite/blob/v0.9.30/docs/first-time-setup.md) for hosting details.

== Changelog ==

= 0.9.30 =
* Add suggested privacy-policy text to the WordPress Privacy Policy Guide.
* Remove unused Python HTTP dependencies from the local backend.
* Document corresponding source and private storage setup.

= 0.9.29 =
* Show the indexing capacity warning when a draft exceeds the supported limits.
* Direct administrators to the correct usage and interrupted accounting controls.

= 0.9.28 =
* Increase local indexing capacity for substantial multi-document libraries within the existing spending and approval controls.

= 0.9.27 =
* Check indexing capacity before publication and expand short-passage indexing within the existing token budget.
* Sweep inactive research results during maintenance, and let larger backups use the host's available space.

= 0.9.26 =
* Publish confirmed document edits directly, recover interrupted editing storage, and split oversized passages before editing their wording.

= 0.9.25 =
* Browse by passage, correct searchable wording, add missing text, remove passages and apply verified corrections to published editions.

= 0.9.24 =
* Select and edit draft passages directly, preview split and merge boundaries, and use one document list with actions for each edition.

= 0.9.23 =
* Complete permanent deletion when the surviving library matches an earlier publication checkpoint.

= 0.9.22 =
* Permanently delete a published document and its stored copies while retaining unrelated library content.

= 0.9.21 =
* Browse extracted passages in draft and published documents, choose replacements by their wording, and delete unpublished drafts from Documents.

= 0.9.20 =
* Keep repeated section links available on retained drafts and show passage IDs when managing a published document.

= 0.9.19 =
* Compare original PDF pages and extracted text in one review workspace. Follow flagged pages and repeated labels directly, then review the saved document details and publish.

= 0.9.18 =
* Keep upload, review and publication, and index approval together in Documents and first-time setup.

= 0.9.17 =
* Make backup restore available in Maintenance and clarify setup, indexing and website assistant controls.

= 0.9.16 =
* Use the managed Python backend to remove the private workspace.

= 0.9.15 =
* Verify permanent removal cleanup and keep Maintenance available when a retry is needed.

= 0.9.14 =
* Add administrator-confirmed permanent assistant data removal in Maintenance.
* Preserve assistant data on deactivation, update and ordinary deletion.

= 0.9.13 =
* Keep the transfer controls disabled while status loads and allow a refresh if loading fails.

= 0.9.12 =
* Use one temporary export or restore at a time. Download and keep your backup ZIP before starting another transfer.
* Allow retry when cleanup of a prepared restore is interrupted.

= 0.9.11 =
* Keep discarded backup links inactive through interrupted cleanup and expire retained backups independently.
* Check existing usage history even for empty imports and read archive records in any order.

= 0.9.10 =
* Preserve completed backups through failed or canceled replacement and reject stale cancellation.
* Verify each restored history row by its primary key regardless of collation order.

= 0.9.9 =
* Check private restore eligibility before accepting an upload and preserve the last completed backup when a restore is canceled.
* Verify compatible history columns and exact stored values before publishing restored data.

= 0.9.8 =
* Keep the previous completed backup when a new capture fails and tie automatic downloads to the capture that produced them.
* Recover interrupted transfer cleanup and retain private diagnostic logging.

= 0.9.7 =
* Withdraw previous export results before capturing a fresh backup and keep transfer diagnostics out of responses.
* Prepare fixed migration statements and normalize WordPress request values at their existing handlers.

= 0.9.6 =
* Require confirmation before resuming interrupted private backup transfers.
* Keep internal failure details out of migration responses and report historical retention failures in the host PHP log.
* Preserve guided setup progress after a verified setup submission.

= 0.9.5 =
* Added shortcode and floating website placements with native WordPress sign-in and optional visitor access.
* Improved known model-availability handling and clarified backup and recovery.
* Website visitors use the installation-wide research mode selected by an administrator.

= 0.9.4 =
* Added Fast, Evidence-first and Economy with a per-administrator default.
* Improved guided setup, readiness explanations and recovery of approved queued index jobs.
* Retained matched updates, dated citations and installation-wide spending controls.
