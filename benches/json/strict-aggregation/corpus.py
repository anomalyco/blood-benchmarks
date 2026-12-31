#!/usr/bin/env python3
"""Deterministic generated JSON, no external data and no checked-in large fixtures."""
import argparse
import hashlib
import json
import pathlib
import random
import subprocess

OFFSET, PRIME, MASK = 14695981039346656037, 1099511628211, (1 << 64) - 1
def mix(h, v):
    return ((h ^ v) * PRIME) & MASK

def string_hash(s):
    h = OFFSET
    for b in s.encode("utf-8"):
        h = mix(h, b)
    return h

def update(state, row):
    rows, count, total, h = state
    return (rows + 1, count + int(row["error"]),
            total + (row["latency"] if row["error"] else 0),
            mix(mix(mix(mix(h, row["id"]), string_hash(row["service"])),
                    int(row["error"])), row["latency"]))

def expected(rows):
    s = (0, 0, 0, OFFSET)
    for r in rows:
        s = update(s, r)
    return " ".join(map(str, s)) + "\n"

def record(i=1, svc="é😀", error=True, latency=15):
    return dict(id=i, service=svc, error=error, latency=latency)

def cases():
    rng = random.Random(270901)
    for n in range(100):
        rs = []
        for i in range(rng.randrange(50)):
            r = record(rng.getrandbits(64), rng.choice(["café", "😀", 'quote"', "slash\\", "long name"*8, "newline\n"]), rng.choice([True, False]), rng.randrange(10000))
            fields = list(r.items())
            rng.shuffle(fields)
            rs.append(dict(fields))
        yield f"valid-{n}", json.dumps(rs, ensure_ascii=bool(n%2), indent=2 if n%3==0 else None).encode(), expected(rs)
    yield "escaped-key", br'[{"\u0069d":0,"serv\u0069ce":"\uD83D\uDE00","error":true,"latency":42}]', expected([record(0, "😀", True, 42)])
    yield "maximum-u64", json.dumps([record(MASK, "x", True, MASK)]).encode(), expected([record(MASK,"x",True,MASK)])
    invalid = {
        "root-object": b"{}", "root-scalar": b"1", "row-array": b'[[1,"x",true,2]]', "row-null": b"[null]",
        "missing": b'[{"id":1,"service":"x","error":true}]',
        "unknown": b'[{"id":1,"service":"x","error":true,"latency":2,"extra":1}]',
        "duplicate": b'[{"id":1,"service":"x","error":true,"latency":2,"latency":3}]',
        "duplicate-escaped": br'[{"id":1,"\u0069d":2,"service":"x","error":true,"latency":2}]',
        "wrong-type": b'[{"id":1,"service":"x","error":"true","latency":2}]',
        "numeric-string": b'[{"id":1,"service":"x","error":true,"latency":"2"}]',
        "trailing-comma": b'[{"id":1,"service":"x","error":true,"latency":2},]',
        "trailing-content": b"[] 123",
        "incomplete": b'[{"id":1,"service":"x","error":true,"latency":2}',
        "invalid-escape": br'[{"id":1,"service":"\q","error":true,"latency":2}]',
        "lone-high-surrogate": br'[{"id":1,"service":"\ud800","error":true,"latency":2}]',
        "lone-low-surrogate": br'[{"id":1,"service":"\udc00","error":true,"latency":2}]',
        "invalid-pair": br'[{"id":1,"service":"\ud800\u0041","error":true,"latency":2}]',
        "integer-overflow": b'[{"id":1,"service":"x","error":true,"latency":18446744073709551616}]',
        "sum-overflow": b'[{"id":1,"service":"x","error":true,"latency":18446744073709551615},{"id":2,"service":"y","error":true,"latency":1}]',
        "negative": b'[{"id":1,"service":"x","error":true,"latency":-1}]',
        "negative-zero": b'[{"id":1,"service":"x","error":true,"latency":-0}]',
        "fraction": b'[{"id":1,"service":"x","error":true,"latency":1.0}]',
        "exponent": b'[{"id":1,"service":"x","error":true,"latency":1e2}]',
        "leading-zero": b'[{"id":1,"service":"x","error":true,"latency":01}]',
        "invalid-utf8": b'[{"id":1,"service":"\xff","error":true,"latency":2}]',
    }
    for name, data in invalid.items():
        yield name, data, None
    for n in range(80):
        r = record(rng.randrange(1000), error=bool(n%2), latency=rng.randrange(10000))
        if n%4==0: r.pop(rng.choice(list(r)))
        elif n%4==1: r["extra"]=n
        elif n%4==2: r["latency"]=str(r["latency"])
        else: r["service"]=None
        yield f"invalid-{n}", json.dumps([r]).encode(), None

def generate(out, smoke):
    rng = random.Random(270907)
    sizes = [("small", 1000)] if smoke else [("small", 1000),("medium",48000),("large",400000)]
    manifest = []
    out.mkdir(parents=True,exist_ok=True)
    for tier,n in sizes:
        p=out/f"{tier}.json"
        state=(0,0,0,OFFSET)
        with p.open("w",encoding="utf8",newline="\n") as f:
            f.write("[\n")
            for i in range(n):
                r=record(rng.getrandbits(40),rng.choice(["backend","operación-ñ","conexión/Internet",'quote"slash\\',"😀","alerta de servicio"+"x"*60]),rng.randrange(7)<2,rng.randrange(500000))
                state=update(state,r)
                fields=list(r.items())
                rng.shuffle(fields)
                if i:f.write(",\n" if i%11==0 else ",")
                f.write(json.dumps(dict(fields),ensure_ascii=bool(i%3),separators=(",",":") if i%5 else (", ",": ")))
            f.write("\n] ")
        output=" ".join(map(str,state))+"\n"
        manifest.append(dict(name=tier,file=p.name,rows=n,bytes=p.stat().st_size,
                             input_sha256=hashlib.sha256(p.read_bytes()).hexdigest(),
                             output=output,stdout_sha256=hashlib.sha256(output.encode()).hexdigest()))
    (out/"manifest.json").write_text(json.dumps(manifest,indent=2)+"\n")
    print(f"generated {len(manifest)} deterministic workload(s)")

def verify(out,bins):
    manifest=json.loads((out/"manifest.json").read_text())
    n=0
    test=out/"case.tmp"
    try:
        for name,content,want in cases():
            test.write_bytes(content)
            for cmd in bins:
                p=subprocess.run([cmd,str(test)],capture_output=True,timeout=10)
                ok=(p.returncode==0 and p.stdout==want.encode()) if want is not None else (p.returncode==1 and not p.stdout)
                if not ok: raise SystemExit(f"FAIL {name} {pathlib.Path(cmd).name}: exit={p.returncode} stdout={p.stdout!r}")
                n+=1
        for m in manifest:
            p=out/m["file"]
            if hashlib.sha256(p.read_bytes()).hexdigest()!=m["input_sha256"]:raise SystemExit("input digest mismatch")
            for cmd in bins:
                proc=subprocess.run([cmd,str(p)],capture_output=True,timeout=60)
                if proc.returncode!=0 or hashlib.sha256(proc.stdout).hexdigest()!=m["stdout_sha256"]:raise SystemExit(f"output mismatch: {m['name']} {pathlib.Path(cmd).name}")
        print(f"PASS {n} correctness invocations; {len(manifest)} workload hashes x {len(bins)} binaries")
    finally:
        test.unlink(missing_ok=True)

if __name__=="__main__":
    ap=argparse.ArgumentParser()
    ap.add_argument("action",choices=["generate","verify"])
    ap.add_argument("--output",type=pathlib.Path,required=True)
    ap.add_argument("--smoke",action="store_true")
    ap.add_argument("--bin",action="append",default=[])
    a=ap.parse_args()
    if a.action=="generate":generate(a.output,a.smoke)
    elif len(a.bin)<2:ap.error("at least two --bin arguments are needed")
    else:verify(a.output,a.bin)
