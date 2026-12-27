# Diagram sources

Drawn with [RelaDraw](https://github.com/reladraw/reladraw) 0.40.0 (npm package `reladraw`). The report shows the `.svg` files; edit the `.reladraw` files and render again:

```bash
for f in *.reladraw; do
  npx --yes reladraw@0.40.0 check "$f"
  npx --yes reladraw@0.40.0 render "$f" -o "${f%.reladraw}.svg"
done
```

The committed files were made with the same version from an unpacked package: `node <package>/dist/cli.js render <name>.reladraw -o <name>.svg`. `check` gives no findings on any of them. The theme (`print`, black on white) is set in each source file.
