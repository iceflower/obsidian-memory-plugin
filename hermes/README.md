# obsidian-memory (Hermes Agent plugin)

[Hermes Agent](https://github.com/NousResearch/hermes-agent)용 obsidian-memory 플러그인. 설치: 저장소 루트에서 `node install.mjs hermes` (설치기가 `hermes plugins enable obsidian-memory`까지 실행).
설정 `${HERMES_HOME:-~/.hermes}/obsidian-memory.json`, CLI `node ~/.hermes/plugins/obsidian-memory/scripts/memory.js status` 또는 세션 안에서 `/vault status`.

필요: Node.js 18+ (`PATH`에 없으면 `OBSIDIAN_NODE=/path/to/node`), Python 3.9+ (vault 도구).

## 구조

Hermes 플러그인은 프로세스 안에서 도는 Python 콜백(`__init__.py`의 `register(ctx)`)이다. 메모리 로직은 다른 플러그인과 같은 Node 코어(`core/`, 설치 시 `claude/scripts`에서 복사)에 있고, 훅마다 `scripts/hook.js <mode>`를 짧게 실행해 JSON으로 주고받는다.

```text
~/.hermes/plugins/obsidian-memory/
├── plugin.yaml, __init__.py     # 훅·스킬·/vault 명령 등록
├── scripts/                     # hook.js (Python↔코어 브리지), memory.js CLI 래퍼, _runtime.js
├── core/                        # 공용 Node 코어 (설치 시 복사)
├── skills/                      # obsidian-memory:<skill> 로 등록 (~/.hermes/skills에 복사하지 않음)
└── assets/vault/                # vault setup 자산
```

## 훅

| Hermes 훅 | 동작 |
|---|---|
| `pre_llm_call` | 프롬프트 기록. 세션 첫 턴(`is_first_turn`)과 compaction 직후 첫 턴에 메모리 컨텍스트를 `{"context": ...}`로 주입 (Hermes는 system prompt가 아니라 user message에 붙인다 — prompt cache 유지) |
| `pre_tool_call` (`terminal`, `write_file`, `patch`) | 보호 경로(다른 agent private 폴더, `memory_decisions.md` 직접 수정, RAW 원본 덮어쓰기, 공용 도구 스크립트, `12-shared/locks/` 임대 기록, 자동 반영 정책이 든 설정 파일)면 `{"action": "approve"}`로 **사용자 승인** 요청. V4A 패치(`*** Update File:`)도 검사 |
| `post_tool_call` | 성공한(`status == "ok"`) 터미널 명령과 쓰기/패치 파일 기록 |
| `transform_tool_result` (`terminal`) | `git push` 뒤에 결과 끝에 메모리 업데이트 리마인더 추가 |
| `post_llm_call` | 마지막 assistant 응답 기록 |
| `on_session_end` | (Hermes에서는 매 턴 끝에 발생) 세션 초안 갱신 |
| `post_compaction` | 초안 갱신 + 다음 턴에 컨텍스트 재주입. compaction으로 session id가 바뀌면 로그를 새 id로 이어 붙임 |
| `on_session_finalize` | 초안 갱신 후 세션 로그 삭제 |

세션 로그는 `${HERMES_HOME}/obsidian-memory/sessions/<session_id>.json`에 저장된다. 그래서 `hermes --resume`이나 gateway를 재시작해도 초안이 끊기지 않는다. 초안은 `12-<agentId>/session-drafts/`에 쓰며 canonical이 아니다. 프롬프트가 3개 미만이고 바뀐 파일도 없는 세션은 건너뛴다.

훅이 실패하면(node 없음, 타임아웃 등) 로그만 남기고 에이전트 동작은 막지 않는다. 그래서 guard도 이때는 통과시킨다.

## 명령·스킬

- `/vault <args>`: `memory.js`를 세션 cwd에서 실행하고 출력을 돌려준다 (`/vault status`, `/vault search 키워드`, `/vault done "..."`). `/memory`는 Hermes 내장 명령이라 이름을 `/vault`로 했다.
- 스킬: `obsidian-memory:obsidian-memory`, `:remember`, `:session-summary`, `:wiki`, `:wiki-ingest`, `:wiki-promote`, `:wiki-lint`, `:vault-ops` (`skill_view("obsidian-memory:wiki")`).

## 참고

- Hermes 내장 `memory` 도구(MEMORY.md/USER.md)는 그대로 두고, 프로젝트 작업·결정·교정은 vault에 쓰도록 스킬에 안내한다.
- 프로필(`hermes -p <name>`)을 쓰면 `HERMES_HOME`이 프로필 디렉터리가 된다. 설정 파일도 프로필별로 두거나 `OBSIDIAN_MEMORY_CONFIG`로 공유한다. 프로필마다 다른 agent id가 필요하면 `agentId`를 따로 지정한다.
- 플러그인을 끄려면 `hermes plugins disable obsidian-memory`.
