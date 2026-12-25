"""실험용(병합하지 않음): 독해 모델이 질문·조각 쌍에 주는 점수를 로그로 남긴다."""
import base64, copy, gzip, json, sys, tempfile, time
from pathlib import Path
sys.path.insert(0, "scripts")
import numpy as np
import onnxruntime as ort
import studio_benchmark as sb
from huggingface_hub import hf_hub_download
from tokenizers import Tokenizer

lang, repo, file, tokrepo = sys.argv[1:5]
kind = sys.argv[5] if len(sys.argv) > 5 else "qa"
path = Path(f"data/qa/{lang}.json")
bench = sb.load_qa(path, 400, 300, 100)
used = {r["id"] for k in ("answerable", "absent", "trap") for r in bench[k]}
sb.SEED = "p2-02-tune"
tune = sb.load_qa(path, 400, 300, 150)
for k in ("answerable", "absent", "trap"):
    tune[k] = [r for r in tune[k] if r["id"] not in used]
model = hf_hub_download(repo, file)
try:
    hf_hub_download(repo, file + "_data")
except Exception:
    pass
tok = Tokenizer.from_file(hf_hub_download(tokrepo, "tokenizer.json"))
tok.no_padding()
tok.enable_truncation(max_length=512, strategy="only_second")
o = ort.SessionOptions(); o.intra_op_num_threads = 4
sess = ort.InferenceSession(model, sess_options=o, providers=["CPUExecutionProvider"])
names = {i.name for i in sess.get_inputs()}
print("inputs", names, [x.name for x in sess.get_outputs()], flush=True)

def run(q, text):
    e = tok.encode(q, text)
    feed = {"input_ids": np.array([e.ids]), "attention_mask": np.array([e.attention_mask]), "token_type_ids": np.array([e.type_ids])}
    out = sess.run(None, {k: v for k, v in feed.items() if k in names})
    if kind == "cross":
        return [round(float(np.asarray(out[0]).reshape(-1)[0]), 3)]
    s, t = (np.asarray(x[0], dtype=np.float64) for x in out[:2])
    null = s[0] + t[0]
    ok = np.array([i == 1 for i in e.sequence_ids])
    s2, t2 = np.where(ok, s, -1e9), np.where(ok, t, -1e9)
    m = np.triu(s2[:, None] + t2[None, :]) - np.tril(np.full((len(s), len(s)), 1e10), -1) - np.triu(np.full((len(s), len(s)), 1e10), 40)
    i, j = np.unravel_index(int(m.argmax()), m.shape)
    # 참고: 확률 형태도 남긴다
    def soft(x):
        x = np.where(ok | (np.arange(len(x)) == 0), x, -1e9); x = np.exp(x - x.max()); return x / x.sum()
    ps, pt = soft(s), soft(t)
    return [round(float(m[i, j]), 2), round(float(null), 2), round(float(ps[0] * pt[0]), 4), e.offsets[i][0], e.offsets[j][1]]

total = {}
for name, data in (("bench", bench), ("tune", tune)):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        b = sb.Lab(Path(tmp), data["texts"], lang, Path("models"))
        ask = [(k, r) for k in ("answerable", "absent", "trap") for r in data[k]]
        found = {}
        for label, spec in (("base", b.start), ("e5", sb.hybrid(b.start, True))):
            b.use(spec, label)
            for k, r in ask:
                st = [x for x in b.ask(r["question"], "retrieve")["stages"] if x.get("candidates")]
                found.setdefault(r["id"], {})[label] = [c["chunk_id"] for c in st[-1]["candidates"]][:6] if st else []
        rows, t0, n = [], time.time(), 0
        for k, r in ask:
            cids = list(dict.fromkeys(found[r["id"]]["base"] + found[r["id"]]["e5"]))
            chunks = [b.chunks[c] for c in cids]
            sc = [run(r["question"], c.text) for c in chunks]
            n += len(sc)
            loc = [[int(b.names[c.document_id][1:5]), c.char_start, c.char_end] for c in chunks]
            rows.append([k, r["id"], [cids.index(x) for x in found[r["id"]]["base"]], [cids.index(x) for x in found[r["id"]]["e5"]], loc, sc])
        total[name] = rows
        print(name, len(rows), n, "pairs", round((time.time() - t0) / n * 1000, 1), "ms/pair", flush=True)
blob = base64.b64encode(gzip.compress(json.dumps(total, separators=(",", ":")).encode(), 9)).decode()
for i in range(0, len(blob), 3000):
    print("@@" + blob[i : i + 3000])
print("@@END")
