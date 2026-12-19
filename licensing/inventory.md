# Aurora Reference Lite 0.9.30 licensing inventory

Jordan Lafond owns the original code shared by Aurora Reference Lite and Aurora Reference Professional. TCRC Contract Assistant is the historical predecessor under the same copyright owner. Aurora Home Systems publishes this Lite distribution. See [NOTICE.txt](../NOTICE.txt) for copyright and licensing and [LICENSE](../LICENSE) for the GPL-3.0-or-later terms. Historical releases retain their original terms.

The included [Contract Chunker script](../contract-chunker/contract_chunker.py) is unchanged from commit `d339c019ae72dc143088722c270615d3bf34e7e7`. Its SHA-256 is `bf00222b815624d79f618426399fe2ff8beddc56b8cdb95cf774c0953d6b1ef8`. Jordan's additional GPL-3.0-or-later grant for his included code is recorded in the notice. The [original AGPLv3 text](../contract-chunker/contract-chunker-LICENSE.txt) is preserved alongside the script.

## Shipped dependencies

| Distribution | Terms and records |
| --- | --- |
| pypdf 7.2.0 | BSD-3-Clause. [Notice](notices/python/pypdf/LICENSE) |
| typing-extensions 4.16.0 | PSF-2.0. [Notice](notices/python/typing-extensions/LICENSE) |
| Tiktoken 0.12.0+aurora.1.lite | MIT with [native components and notices](../dependencies/tiktoken/wheel-notice-inventory.json), including Rust and Unicode notices. [MIT notice](notices/python/tiktoken/LICENSE) |

[Upstream source and wheel pins](upstream-provenance.json), [shipped notice hashes](python-notices.json) and the [three native payload hashes](native-extensions.json) identify the release inputs. See [the tokenizer build and provenance](../dependencies/tiktoken/README.md) for the locked Rust graph and the metadata-only wheel repack. The ZIP includes the dependency notices and a separate copy of the MIT vocabulary notice.

Requests, urllib3, Charset Normalizer, idna and certifi were removed from the 0.9.30 distribution. The six Charset Normalizer extensions and their Cython and profiling-source records apply to the frozen predecessor. Python regex stays optional in the Tiktoken sources and is outside the Lite lock.

## Vocabulary

The hash-verified tiktoken 0.12.0 source [encoding definition](https://github.com/openai/tiktoken/blob/0.12.0/tiktoken_ext/openai_public.py) pins `cl100k_base.tiktoken` to SHA-256 `223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7`. The supplied offline file matches. On April 5, 2023 the upstream collaborator hauntsaninja confirmed in [OpenAI tiktoken issue 92](https://github.com/openai/tiktoken/issues/92) that the repository license applies to the encoding files. The question specifically identified this externally hosted file. This is direct upstream evidence supporting MIT redistribution. The distribution includes the [unaltered MIT notice](notices/python/tiktoken/LICENSE) separately for the vocabulary as well as inside the wheel. The separate blob has no attached grant in our inputs. On 2026-12-16 the owner accepted reliance on the upstream MIT clarification for this exact hash-pinned vocabulary. Its notice and provenance accompany the versioned source archive. The exact download is independently hash-pinned in the build and stored in the source archive.
