# obsidian-memory (OpenCode plugin)

OpenCode용 obsidian-memory 플러그인이다. 설치: 저장소 루트에서 `node install.mjs opencode` → OpenCode 재시작.
설정 `${XDG_CONFIG_HOME:-~/.config}/opencode/obsidian-memory.json` (우선순위 `OBSIDIAN_*` env > 파일 > 기본값).

## 구성

| 경로 | 역할 |
|---|---|
| `plugins/obsidian-memory.js` | 세션 컨텍스트·회상 주입, 세션 초안 기록, 보호 경로 권한 게이트, `memory_*` 도구 등록 |
| `commands/obsidian-memory:*.md` | `/obsidian-memory:{wiki,wiki-ingest,wiki-promote,wiki-lint,promotion,remember,session-summary,vault-ops}` 슬래시 명령 |
| `opencode.policies.jsonc` | Claude 플러그인 스킬(`skill:*`) 중복 로드 차단용 `integration.use` `deny` 정책 예시 |

## 도구 (`memory_*`)

- **메모리·검색:** `memory_configure`, `memory_list`, `memory_search`, `memory_done`, `memory_focus`, `memory_decision`, `memory_correction`, `memory_backlog`, `memory_read`, `memory_append`, `memory_recall`, `memory_retrieve`
- **위키·운영 도구:** `memory_setup`, `memory_raw_intake`, `memory_raw_record`, `memory_wiki_lint`, `memory_wiki_promote`, `memory_graph`, `memory_op`
- **승인 게이트:** `memory_op`와 `memory_wiki_promote`에서 `--apply` / `--mark` / `rollback`을 실행할 때는 사용자 확인을 거친 뒤 `approved=true`를 전달한다(서브프로세스에 `MEMORY_OPERATOR_APPROVED=1` 설정).
