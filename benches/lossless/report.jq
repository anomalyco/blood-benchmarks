# jq -er -f benches/lossless/report.jq results/v0.0.19/lossless.json
def two: (. * 100 | round) / 100;
def interval: "[\(.ci_lo|two), \(.ci_hi|two)]";
def release: split("/")[-1] | rtrimstr(".tar.xz");
def median:
  sort | (length / 2 | floor) as $i |
  if length % 2 == 1 then .[$i] else ((.[$i - 1] + .[$i]) / 2) end;
def valid($n; $digest; $label):
  .schema == "bbench.v1" and .parity_ok and .parity_checked
  and .config.isa_mode == "forbid-avx512" and .config.tier == "idiomatic-safe"
  and .config.runs == $n and .config.order == "ingested" and .config.ingested_jsonl
  and .config.cpu_target == "x86-64-v3" and .publication_tier == "exploratory"
  and [.results[].name] == ["reference", $label]
  and [.results[].parity.status] == ["BASELINE", "PASS"]
  and all(.results[]; .disqualified == false
          and .parity.digest == $digest and .parity.parity_hash == "sha256"
          and .parity.checked and .parity.matches_baseline and .parity.exit_code == 0
          and .parity.stdout_bytes > 0 and (.samples|length) == $n
          and .coded_bytes > 0 and .resources.peak_rss_median_bytes > 0
          and .resources.peak_rss_median_bytes == ([.samples[].peak_rss_bytes] | median)
          and ((.stats.median_s * 1e9 - ([.samples[].wall_ns] | median)) | fabs) < 0.01)
  and (.results[1].speedup|length) == 1
  and all(.results[1].speedup[]; .ratio > 0 and .ci_lo > 0 and .ci_hi >= .ci_lo)
  and all(.results | to_entries[]; .key as $i |
          all(.value.samples | to_entries[]; .key as $k |
              .value.round == $k and .value.seq == ($k*2 + (if $k%2 == 0 then $i else 1-$i end))
              and .value.predecessor == (if .value.seq == 0 then null else $k%2 end)
              and .value.wall_ns > 0 and .value.peak_rss_bytes > 0 and .value.exit_code == 0));
def sizes($a; $b):
  (100 * ($b - $a) / $a) as $d |
  "\($a) → \($b) (\(if $d > 0 then "+" else "" end)\($d*10000|round/10000)%\(if $d > 1 then ", larger" else "" end))";
def expected:
  . as $plan | .workload[] | .name as $name |
  [$name, "decode", null],
  (if .codec == "flac" then $plan.flac.levels[] | [$name, "encode", .]
   else [$name, "encode", null] end);
def reason: if .reason then " (\(.reason))" else "" end;
def row($plan):
  . as $row | ($plan.workload[] | select(.name == $row.input)) as $w |
  $plan.run.pairs as $n |
  if (.paired|valid($n; $w.raw_sha256; "blood")) and (.control|valid($n; $w.raw_sha256; "repeat"))
      and all(.control_load_1m, .paired_load_1m; length == 2*$n and all(.[]; type == "number" and . >= 0))
      and (.control.results[0].coded_bytes == .control.results[1].coded_bytes)
      and (.paired.results[0].coded_bytes == .control.results[0].coded_bytes)
      and (.action == "encode" or .paired.results[0].coded_bytes == .paired.results[1].coded_bytes)
  then . else error("parity, schedule or measurement missing for \(.input) \(.action)") end |
  .paired.results as $r |
  (.paired.results[1].speedup|to_entries[0]) as $verdict |
  (.control.results[1].speedup|to_entries[0]) as $control |
  (if .level == null then .action else "\(.action) vs level \(.level)" end) as $action |
  (if .action == "encode" then sizes($r[0].coded_bytes; $r[1].coded_bytes) else "\($r[0].coded_bytes) (input)" end) as $size |
  ["\($w.codec) \(.input)", $action, ([$r[].stats.median_s * 1000|two] | join(" → ")),
   "\($verdict.value.ratio|two)× \($verdict.value|interval)", "\($control.value|interval) \($control.key)\($control.value|reason)",
   ($verdict.key + ($verdict.value|reason)),
   $size, 0, ([$r[].resources.peak_rss_median_bytes / 1048576|two] | join(" → "))] |
  "| " + (map(tostring) | join(" | ")) + " |";

.plan as $plan |
if .schema != "lossless.v1" or ($plan.workload|length) == 0
    or ([.rows[]|[.input,.action,.level]]|sort) != ([$plan|expected]|sort)
    or (.zmm_references|keys) != ["bbench", "ffv1-ref", "flac-ref", "native", "toolchain/blood"] or any(.zmm_references[]; . != 0)
then error("incomplete lossless.v1 receipt") else . end |
"# Lossless codec results",
"",
"**Exploratory, shared VM.** [Blood source `\($plan.blood.commit[0:10])`](\($plan.blood.repo)/tree/\($plan.blood.commit))\(if $plan.blood.visibility == "public" then "" else " (\($plan.blood.visibility))" end), built with compiler \($plan.blood.seed). References: \($plan.flac.url|release) and \($plan.ffv1.url|release). One thread on CPU \(.pinned_cpu). Peak one-minute load: \([.rows[]|.control_load_1m[],.paired_load_1m[]]|max). These results are excluded from headline counts.",
"",
"Each cell measures a fresh conversion in memory. Arrows show reference → Blood. Times are medians. The paired ratio and 95% interval come from bbench; above one favors Blood. A/A runs the reference twice. The verdict is the statistical result for the pair. Wide or bimodal controls make a lead less certain.",
"",
"Each row passed exact sample comparison. The two FFV1 encoders emitted identical packets. Video sizes include each encoder’s configuration record for one frame. Peak RSS covers the process. Blood uses its default allocator; C uses glibc and the codec libraries.",
"",
"| Input | Operation | ms | Ratio (95%) | A/A (95%) | Verdict | Encoded bytes | Max sample error | Peak MiB |",
"|:--|:--|--:|:--|:--|:--|--:|--:|--:|",
(.rows[]|row($plan)),
"",
"[Method and inputs](BUILD.md) · [Raw samples](../../results/\($plan.blood.seed)/lossless.json)"
