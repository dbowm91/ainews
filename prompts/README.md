# Prompt files

These are fallback prompts. The source of truth is `pipeline.yaml` (`system_prompt`
fields under each pipeline stage). These files are only used when `pipeline.yaml`
does not define a `system_prompt` for a given role.

Keep the YAML system prompts and these files in sync: tests compare normalized prompt
text for selector, researcher, writer, editor, and newsletter roles, and verify that the
A/B `control` variants match `writer.txt` and `editor.txt`.

Every prompt that embeds untrusted content must include an untrusted-data instruction
boundary. The writer and editor mandatory editorial policy is appended in code, so do
not duplicate it in these files or in `pipeline.yaml`.

The subagent templates `subagent_research_synthesis.txt` and
`subagent_edit_contextualization.txt` must match their inline fallbacks in
`services/subagent/prompt_templates.py`.
