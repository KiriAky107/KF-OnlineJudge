# Input is deploy/judge.admission.example.json. A lock from the judge bundle
# binds each advertised capability to its approved runtime catalog.
if ($lock | length) == 0 then
    .legacy
else
    .multi_runtime.capabilities |= map(
        .toolchain = $lock[0].images[
            if .language == "c17" or .language == "cpp20" then "gnu" else .language end
        ].identity | select(.toolchain.image_digest | test("^[0-9a-f]{64}$"))
    )
    | if (.multi_runtime.capabilities | length) != 4 then
        error("incomplete runtime lock")
      elif $spj then
        .multi_runtime.checker_modes = ["spj"]
      else . end
    | if $pinned_only then .legacy = null else . end
end
