# Build a chat assistant with perch

Starting point: an AI-generated "Ultimate Claude-style Chat" for Perchance.
Markdown, KaTeX, inline image gen, vision, streaming, kv memory, dark mode.
Looked finished. Wasn't.

## Bugs the review caught

1. **Plugin imports in the wrong pane**
   `{import:ai-text-plugin}` inside a `<script>` tag. That's main.pjs DSL,
   syntax error in HTML, whole script dead.
2. **Summary interpolation mangled**
   `${n}` became literal `{n}`. Model told to summarize "{n}" messages.
   Fixed with string concatenation, nothing to mangle.
3. **Image gen on every stream chunk**
   `onChunk` re-processed `[[image: ...]]` placeholders. One tag, dozens
   of queued generations. Now images only generate on final text.
4. **Reload regenerated history**
   `loadChat()` generated every past image again. Now placeholders only.
5. **KaTeX delimiters eaten by escaping**
   `"\["` is `"["` in JS, ordinary bracketed text matched as math.
   Fixed with `String.fromCharCode(92)`, zero literal backslashes.
6. **Wrong kv API**
   kv-plugin is folder-scoped: `kv.chat.get/set`, not `kv.get/set`.
   Wrong call fails silently in try/catch, persistence looks fine until reload.
7. **Regex sanitizer**
   Swapped for DOMPurify.
8. **Long user text dumped as wall of text**
   Over 3000 chars renders as a downloadable pasted-text.txt card,
   full text still goes to the model and saved history.

9. **Literal [[ ]] in HTML pane parsed as DSL**
   Placeholder text `[[image: prompt]]` errored: Perchance evaluates
   bracket expressions in HTML before JS runs, even as `&#91;` entities.
   Fix: placeholder set from JS with `String.fromCharCode(91,91)`.

## The fix loop

analyze -> plugin_inspect (kv) -> write_live main.pjs -> write_live index.html
-> generator_test -> stale_check -> save

## Files

- `main.pjs` — plugin imports only
- `index.html` — final working version

Final generator: https://perchance.org/forge-assistant

## 308-rule audit

Ran Recall Deck Doctor's audit engine headless (node, `window` shim)
against these two files: 23/33 automatable checks passing, 2 fail,
8 warn. Fixed alt text, labels, live region, reduced motion, safe
area, press feedback, lazy images, privacy line. Re-audit: 30/33.
Remaining 3 are headless limits, not app bugs: input-labels and
contrast need a real DOM, lighthouse needs a browser.

10. **Push refused: remote diverged from pull baseline**
    Live had mobile CSS that never made it back into this repo, so
    `push_all` refused instead of overwriting. Fix loop: pull
    (force, repo copy is the backup), diff, merge audit fixes on top
    of live, push again. Baseline check caught a real overwrite.
