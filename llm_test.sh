uv run oss-crs prepare \
    --compose-file ./example/atlantis-multilang-wo-concolic-myrun/compose.yaml

echo "prepare complete"

uv run oss-crs build-target \
    --compose-file ./example/atlantis-multilang-wo-concolic-myrun/compose.yaml \
    --fuzz-proj-path ./oss-fuzz/projects/oss-fuzz-example

echo "build-target complete"

uv run oss-crs run \
    --compose-file ./example/atlantis-multilang-wo-concolic-myrun/compose.yaml \
    --fuzz-proj-path ./oss-fuzz/projects/oss-fuzz-example \
    --target-harness fuzz_char_lib \
    --timeout 1800 \
    --early-exit

echo "run complete"