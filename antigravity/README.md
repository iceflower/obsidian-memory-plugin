# obsidian-memory (Google Antigravity plugin)

Antigravity(CLI `agy` · IDE · 2.0)용 obsidian-memory 플러그인. 설치: 저장소 루트에서 `node install.mjs antigravity` → Antigravity 재시작.
설치 위치 `~/.gemini/config/plugins/obsidian-memory/`, 설정 `~/.gemini/obsidian-memory.json`, CLI `node ~/.gemini/config/plugins/obsidian-memory/scripts/memory.js status`.

## 구성

| 경로 | 역할 |
|---|---|
| `plugin.json` | 매니페스트 (JSONC) |
| `hooks.json` | 훅 등록 — 명령은 플러그인 폴더를 cwd로 `sh -c`(Windows `cmd /c`) 실행 |
| `scripts/_runtime.js` | `OBSIDIAN_RUNTIME=antigravity`, `OBSIDIAN_CLI` 설정 후 코어 로딩 (`<plugin>/core/` 또는 저장소의 `claude/scripts/`) |
| `scripts/memory.js` | CLI 래퍼 — Claude 플러그인과 같은 명령, Antigravity 설정·agent id로 기록 |
| `scripts/session-start.js` | SessionStart → 메모리 컨텍스트를 `systemMessage`로 주입 |
| `scripts/guard.js` | PreToolUse(쓰기 도구·`run_command`) → 보호 경로면 `force_ask`, 아니면 `ask` |
| `scripts/post-tool-use.js` + `pre-invocation.js` | `git push` 성공 → 다음 모델 호출 때 1회성 메모리 갱신 리마인더 |
| `scripts/autosave.js` | Stop(매 턴 끝) → transcript로 세션 초안 갱신 |
| `skills/` | `obsidian-memory` · `remember` · `session-summary` · `wiki` · `wiki-ingest` · `wiki-promote` · `wiki-lint` · `vault-ops` |
| `core/`, `assets/vault/`, `skills/obsidian-memory/references/` | 설치 시 복사 (각각 `claude/scripts`, `shared/vault`, `claude/skills/obsidian-memory/references`) |

## Antigravity 훅 규격에서 확인한 점 (agy, 2026-10 실측)

- PreToolUse가 `{}`나 decision 없는 응답을 내면 **도구 실행이 거부된다**. 그래서 가드는 항상 `ask`(일반 권한 흐름 — 허용 규칙·모드·"Always Allow" 존중)나 `force_ask`(항상 확인)를 낸다. `allow`는 권한 확인을 건너뛰므로 쓰지 않는다.
- PostToolUse 출력은 `{}`만 받으며 컨텍스트 주입이 안 된다 → `git push` 리마인더는 marker 파일 + PreInvocation `ephemeralMessage`로 구현.
- PreCompact/SessionEnd가 없다 → Stop 훅에서 매 턴 초안을 갱신 (대화당 하루 1개, 검토 후에는 건드리지 않음).
- 훅 입력 transcript는 `transcript_full.jsonl` (`USER_INPUT`의 `<USER_REQUEST>`, `PLANNER_RESPONSE.tool_calls`). 파일 쓰기 도구 이름은 버전별로 다르다 (`write_file`·`write_to_file`·`replace_file_content` 등) → matcher에 모두 등록하고 경로 인자 키(`Path`, `TargetFile`, `AbsolutePath` …)를 일반적으로 검사.
