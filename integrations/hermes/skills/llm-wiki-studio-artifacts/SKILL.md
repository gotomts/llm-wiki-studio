---
name: llm-wiki-studio-artifacts
description: "Store requested visual HTML explanations in LLM Wiki Studio and reply with the Studio URL."
version: 0.1.0
author: LLM Wiki Studio
license: MIT
platforms: [macos, linux]
metadata:
  hermes:
    tags: [HTML, diagrams, artifacts, LLM Wiki Studio]
prerequisites:
  commands: [llm-wiki-studio]
---

# LLM Wiki Studio artifacts

Use this skill when the owner asks for a visual HTML explanation, diagram, map, or other
HTML artifact. LLM Wiki Studio is where that HTML is stored and viewed. Do not use it for
ordinary text answers: knowledge from the conversation is synchronized into Studio
automatically, and not every conversation needs a diagram.

## Steps

1. Write one self-contained HTML file to a scratch directory:
   - it starts with `<!DOCTYPE html>` and is UTF-8;
   - CSS, SVG, images and scripts are inline (data URLs for images); it loads nothing from
     the network, because Studio displays it in a sandbox without network access;
   - it is at most 10 MiB.
2. Choose a stable key: a short lowercase, hyphenated name for the subject, such as
   `studio-visual-architecture`. When you revise an artifact you made before, reuse its key:
   Studio keeps every earlier version and makes the new one current, also when you return to
   the HTML of an earlier version.
3. Register the file:

   ```sh
   llm-wiki-studio artifact add \
     --key <key> \
     --file <file> \
     --title "<title>" \
     --description "<description>" \
     --source-type hermes \
     --session-id <session-id> \
     --chat-id <thread-id> \
     --message-id <message-id>
   ```

   `<session-id>` is this Hermes session, `<thread-id>` the Discord thread (or channel) id,
   and `<message-id>` the Discord message that asked for the artifact. Leave out any of
   those three options you do not know: Studio then links the artifact to the topic of that
   thread once it is synchronized. If you know the Studio topic id (`discord-<thread id>`),
   add `--topic <topic id>`.
4. The command prints one JSON line. Reply with its `url`, and say whether `status` was
   `created`, `new-version` or `unchanged`.

## Other destinations

Studio is the storage destination. Publish to Claude.ai, attach the HTML file to Discord,
or upload it anywhere else only when the owner explicitly asks for that in addition, and
still register it in Studio first.

If registration fails, report the error message to the owner. Do not silently fall back to
attaching the file.
