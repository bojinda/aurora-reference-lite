"""Capture byte-comparable output from Aurora's tokenizer and embedding request owner."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import random

from openai_embeddings import (
    EmbeddingConfig, MAX_BODY, MAX_ITEMS, MAX_TOKENS, MODELS, PATTERN,
    Request, TOKENIZER_CONTRACT, batches, load_tokenizer, tokenize,
)
from openai_adapter import AdapterError

CASES = {
    "empty": "",
    "english-contractions": "I'll, WE'RE, won't, you've, shouldn't, we'd; 001 12 123 1234.5.",
    "latin-nfc": "Café, Straße, français, español, tiếng Việt, português.",
    "latin-nfd": "Cafe\u0301, tie\u0302\u0301ng Vie\u0323\u0302t.",
    "greek-cyrillic": "Ελληνικά · співпраця · Ёжик и цифры 123.",
    "arabic-hebrew": "العَرَبِيَّة ١٢٣٤ — שָׁלוֹם 12\u200f!",
    "indic": "हिन्दी, বাংলা, தமிழ், తెలుగు १२३४",
    "east-asian": "中文没有空格。日本語の契約、한글 조항 12.3.",
    "southeast-asian": "ภาษาไทยไม่มีช่องว่าง — မြန်မာစာ",
    "emoji-and-controls": "👩🏽‍🔧 👨‍👩‍👧‍👦 🇨🇦 ♥︎ ❤️ A\u200bB\u200cC\u200dD\x00",
    "punctuation": "“quoted” ‘text’ — – … ... (!?) «§ 2.1(b)(ii)» ・ ⟦A⟧",
    "whitespace": " \t A\r\n\r\n\t B\rC\nD  \t\u00a0\u202f\u2009\u2003\u2028\u2029   ",
    "whitespace-only": "\t \n\r\n\u00a0 ",
    "special-looking-literals": "<|endoftext|> <|fim_prefix|> <|im_start|> <|reserved_special_token_0|>",
    "plain-document": "Fictional training handbook\nARTICLE 2 — TRAINING\n2.1 Eligibility\n(a) Terms apply.",
    "markdown-structure": "# Article 2\n\n## § 2.1\n- One\n- Two\n\n| Day | Credit |\n|---|---:|\n| 1 | 12 |",
    "pdf-extraction": "<!-- Page 1 -->\nARTICLE 2\n2.1 Em-\nployment\f<!-- Page 2 -->\n§ 2.2 ﬁnal result\n",
    "json-literal": '{"scope":"training","date":"2026-06-01","source":"rev:span-4","text":"a\\nb"}',
    "research-question": "Under § 2.1(b), how many credits apply on 2026-06-01, and what exception governs?",
    "research-prompt": "Use only reviewed excerpts. Cite the controlling passage and explain any exception.\n"
                       "Question: How many credits apply?\nEvidence [R1:span-4]: A trainee receives twelve credits.",
    "selector-protection": "Select governing provisions and required context. Return JSON with candidate IDs "
                           'and rationale. Candidates: ["R1:span-4","R2:span-7"].',
    "selector-refinement": "Review remaining excerpts for relevant exceptions, keep required context, and "
                           'return {"release":["R2:span-7"]} only if removal is supported.',
    "unicode-replacement": "before\ud800after",
}

def check_rejected(call, reason):
    try:
        call()
    except AdapterError as error:
        assert error.reason == reason, error.reason
    else:
        raise AssertionError(f"Expected {reason}")

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("vocabulary", type=Path)
    args = parser.parse_args()
    tokenizer = load_tokenizer(args.vocabulary)
    rng = random.Random(2947)
    alphabet = tuple("Aaßİé\u0301αЯيאह泰中한🙂\u200d012٣٤/'—. \n\t\u00a0")
    corpus = dict(CASES)
    for n in range(256):
        corpus[f"seed-{n:03d}"] = "".join(rng.choices(alphabet, k=1 + n % 87))
    tokens = {}
    for label, value in corpus.items():
        ids = tokenizer.encode_ordinary(value)
        expected = value.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
        assert tokenizer.decode_bytes(ids) == expected.encode("utf-8"), label
        tokens[label] = {
            "input_sha256": sha256(value.encode("utf-8", "surrogatepass")).hexdigest(),
            "ids": ids,
        }
    models = {}
    for name in sorted(MODELS):
        cfg = EmbeddingConfig(name, "0"*64, project="proj_fictional_parity")
        inputs = [tokenize(tokenizer, value) for label,value in corpus.items()
                  if label not in {"empty", "unicode-replacement"}]
        item = tokenize(tokenizer, " hello")
        assert len(item) == 1
        assert [len(req.inputs) for req in batches(cfg, [item] * (MAX_ITEMS + 1))] == [MAX_ITEMS, 1]
        cap = tokenize(tokenizer, " hello" * MAX_TOKENS)
        assert len(cap) == MAX_TOKENS
        assert [req.tokens for req in batches(cfg, [cap, item])] == [MAX_TOKENS, 1]
        check_rejected(lambda: Request(cfg, (cap + item,)), "embedding_input_limit")
        check_rejected(lambda: tokenize(tokenizer, "A" * (MAX_BODY + 1)), "invalid_embedding_text")
        check_rejected(lambda: tokenize(tokenizer, ""), "invalid_embedding_text")
        models[name] = {
            "vector_identity": cfg.vector_identity,
            "ordinary_batches": [
                {"admission": req.admission(), "body_sha256": sha256(req.body).hexdigest()}
                for req in batches(cfg, inputs)
            ],
            "boundary_batches": [req.admission() for req in batches(cfg, [cap, item])],
        }
    print(json.dumps({
        "vocabulary_sha256": sha256(args.vocabulary.read_bytes()).hexdigest(),
        "pattern_sha256": sha256(PATTERN.encode()).hexdigest(),
        "tokenizer_contract": TOKENIZER_CONTRACT,
        "samples": tokens,
        "models": models,
    }, sort_keys=True, separators=(",", ":")))

if __name__ == "__main__":
    main()
