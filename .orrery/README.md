# Orrery project files

This directory registers Pounce with Orrery under the `pounce/` prefix.
The application steps are in
[project-applications.md](https://github.com/lbliii/orrery/blob/main/docs/project-applications.md).

Skill Stars need no MCP `endpoint` and no publisher consent file. Orrery
reads the skill from a verified default-branch commit and serves it to
agents.

During the application, write the one-time repository challenge to
`.orrery/namespace-proof.txt` with no trailing newline. Remove that file
after verification.
