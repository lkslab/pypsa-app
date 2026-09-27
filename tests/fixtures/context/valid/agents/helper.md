---
name: helper
description: "A subagent with a couple of grants."
mode: subagent
grants:
  workdir-read:
    prefixes: [scripts]
  shell: {}
request_limit: 10
---
Helper subagent body.
