uv run oss-crs prepare \
  --compose-file ./example/crs-libfuzzer/compose.yaml

echo "prepare complete"

uv run oss-crs build-target \
  --compose-file ./example/crs-libfuzzer/compose.yaml \
  --fuzz-proj-path ./oss-fuzz/projects/oss-fuzz-example

echo "build-target complete"

uv run oss-crs run \
  --compose-file ./example/crs-libfuzzer/compose.yaml \
  --fuzz-proj-path ./oss-fuzz/projects/oss-fuzz-example \
  --target-harness fuzz_char_lib \
  --timeout 1800 \
  --early-exit