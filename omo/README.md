# obsidian-memory (OMO Native / Senpi extension)

OMO native(`omo`, Senpi 엔진)용 obsidian-memory 확장이다. 설치: 저장소 루트에서 `node install.mjs omo` → `omo` 재시작 또는 `/reload`.
설치 위치 `${OMO_CODING_AGENT_DIR:-~/.omo/agent}/extensions/obsidian-memory/`, 설정 `${OMO_HOME:-~/.omo}/obsidian-memory.json`, CLI `node ~/.omo/agent/extensions/obsidian-memory/scripts/memory.js status` 또는 세션 안에서 `/obsidian-memory-vault status`.

필요: Node.js 18+ (`PATH`에 없으면 `OBSIDIAN_NODE=/path/to/node`), Python 3.9+ (vault 도구).

## 구조

```text
~/.omo/agent/extensions/obsidian-memory/
├── package.json                 # "type": "module", "pi": { "extensions": ["./index.js"] }
├── index.js                     # OMO / Senpi ExtensionAPI 훅·/obsidian-memory-vault 명령·스킬 등록
├── scripts/
│   ├── package.json             # "type": "commonjs" (공용 코어 CJS 호환)
│   ├── _runtime.js              # OBSIDIAN_RUNTIME=omo 로더 (호스트 env 오염 방지)
│   └── memory.js                # CLI 래퍼
├── core/                        # 공용 Node 코어 (설치 시 claude/scripts 복사 + package.json)
├── skills/                      # resources_discover로 user 스코프 기여 (8종 + references)
└── assets/vault/                # vault setup 자산 (설치 시 shared/vault 복사)
```

## 훅·동작

| OMO(Senpi) 이벤트 | 동작 |
|---|---|
| `resources_discover` | 번들 `skills/` 8종(`obsidian-memory`, `obsidian-memory-remember`, `obsidian-memory-session-summary`, `obsidian-memory-vault-ops`, `obsidian-memory-wiki`, `obsidian-memory-wiki-ingest`, `obsidian-memory-wiki-promote`, `obsidian-memory-wiki-lint`)을 `scope: "user"`로 등록 (`$name` / `/skill:name`) |
| `session_start` / `before_agent_start` | 루트 세션에서 `memory_active` → `memory_decisions` → 최근 교정 3건 → 활성 교훈 → 저장소 관련 레지스트리 + 위키 요약을 `systemPromptCache: "volatile"`로 주입 (`preview: true`와 `worker` 하위 세션은 부작용 없이 건너뜀) |
| `tool_call` | `write`/`edit`/`multiedit`/`apply_patch`/`bash`/`powershell`/`eval` 호출이 보호 경로(다른 에이전트 개인 폴더, `memory_decisions.md` 직접 수정, RAW 원본, `12-shared/locks/`, 공용 `.py` 도구, `obsidian-memory.json`)를 건드리면 `ctx.ui.confirm`으로 사용자 승인 요청 (비대화형 모드에서는 차단) |
| `tool_result` | 성공한 명령·파일 변경(`details.writtenFiles` 포함)을 세션 상태에 기록하고, `git push` 뒤에 메모리 업데이트 리마인더 추가 |
| `message_end` / `agent_end` / `session_before_compact` / `session_compact` / `session_shutdown` | 대화·파일·명령 이력을 `12-<agentId>/session-drafts/` 비정본 초안으로 갱신 (`session_shutdown`은 quit 예산 보호를 위해 `autoApply` 건너뜀, `session_compact`는 `event.accepted` 확인 후 컨텍스트 재구성) |

## 명령·스킬·공존

- `/obsidian-memory-vault <args>`: `memory.js`를 세션 cwd에서 실행한다 (`/obsidian-memory-vault status`, `/obsidian-memory-vault search 키워드`, `/obsidian-memory-vault done "..."`). OMO 명령·스킬 목록의 가독성을 위해 `obsidian-memory-` prefix를 붙였으며 OMO 내장 `/memory`·`/remember`·`/search`와 겹치지 않는다.
- 스킬: `$obsidian-memory`, `$obsidian-memory-remember`, `$obsidian-memory-session-summary`, `$obsidian-memory-vault-ops`, `$obsidian-memory-wiki`, `$obsidian-memory-wiki-ingest`, `$obsidian-memory-wiki-promote`, `$obsidian-memory-wiki-lint` (`/skill:<name>` 호환).
- OMO 내장 메모리(`~/.omo/memory/`)는 그대로 두고, 프로젝트 작업·결정·교정·LLM Wiki는 Obsidian vault에 기록하도록 스킬에 안내한다.
