# obsidian-memory-plugin

Obsidian vault를 AI 코딩 에이전트의 **영구 메모리 + LLM Wiki**로 쓰는 플러그인 모음.
Claude Code · OpenCode · Google Antigravity · OpenAI Codex · Hermes Agent 플러그인이 같은 vault·같은 도구·같은 규칙(`wiki/AGENTS.md`)을 공유하며, 각각 **독립적으로** 동작한다.
원본: [kkonstvol-lab/obsidian-memory](https://github.com/kkonstvol-lab/obsidian-memory) (MIT, `LICENSE.upstream`).
패턴 원형: Andrej Karpathy의 LLM Wiki — X 게시물 「LLM Knowledge Bases」(2026-04-02, https://x.com/karpathy/status/2039805659525644595)와 Gist [`llm-wiki.md`](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f)(2026-04-04).
> upstream README Credits는 핵심 패턴을 "Tobi Lutke's LLM Wiki idea"로 적었지만, 이를 뒷받침하는 자료는 찾지 못했다. Tobi Lütke는 Karpathy Gist가 추천한 검색 도구 [qmd](https://github.com/tobi/qmd)의 저자다. 이 포트는 패턴 출처를 Karpathy로 표기한다.

## 구조

```text
obsidian-memory-plugin/
├── install.mjs                  # 설치기 (Claude Code / OpenCode / Antigravity / Codex / Hermes Agent, macOS·Linux·Windows)
├── config.example.json          # 설정 예시
├── claude/                      # Claude Code 플러그인 → ~/.claude/skills/obsidian-memory/
│   ├── .claude-plugin/plugin.json
│   ├── hooks/hooks.json         # SessionStart · PreCompact · SessionEnd · Pre/PostToolUse
│   ├── scripts/                 # memory.js CLI, context/autosave/guard 훅, setup
│   └── skills/                  # obsidian-memory · remember · session-summary · wiki · wiki-ingest · wiki-lint · vault-ops
├── opencode/                    # OpenCode 플러그인 → ~/.config/opencode/
│   ├── plugins/obsidian-memory.js
│   ├── commands/obsidian-memory:*.md  # 평면 파일 — OpenCode v2는 커맨드 이름=파일명, /obsidian-memory:wiki 형식
│   └── opencode.policies.jsonc  # 두 플러그인이 한 기기에 있을 때 OpenCode에 넣을 설정 조각
├── antigravity/                 # Antigravity 플러그인 → ~/.gemini/config/plugins/obsidian-memory/
│   ├── plugin.json, hooks.json  # SessionStart · PreToolUse · PostToolUse · PreInvocation · Stop
│   ├── scripts/                 # Antigravity 훅 규격 어댑터 + memory.js CLI 래퍼 (코어는 claude/scripts 재사용)
│   └── skills/                  # Claude 스킬의 Antigravity판 (references는 설치 시 claude에서 복사)
├── codex/                       # Codex 플러그인 → ~/.codex/plugins/obsidian-memory (개인 marketplace로 설치)
│   ├── .codex-plugin/plugin.json, hooks/hooks.json
│   ├── scripts/                 # Codex 훅 어댑터 + memory.js CLI 래퍼 (코어는 claude/scripts 재사용)
│   └── skills/
├── hermes/                      # Hermes Agent 플러그인 → ~/.hermes/plugins/obsidian-memory/ (hermes plugins enable)
│   ├── plugin.yaml, __init__.py # Python 훅(pre_llm_call · pre/post_tool_call · transform_tool_result · on_session_end …) + /vault 명령
│   ├── scripts/                 # hook.js (Python↔Node 코어 브리지), memory.js CLI 래퍼 (코어는 claude/scripts 재사용)
│   └── skills/                  # obsidian-memory:<skill> 로 등록
└── shared/
    ├── vault/                   # vault에 설치되는 자산 (단일 원본): wiki/AGENTS.md, templates, Python 도구
    └── tests/                   # upstream fixture 테스트 + raw_intake·wiki_lint·wiki_review 테스트 (개발용, 설치되지 않음)
```

`shared/vault`는 설치 시 각 플러그인 안으로 복사된다 (`claude` → `assets/vault`, `opencode` → `~/.config/opencode/obsidian-memory/assets/vault`, `antigravity`·`codex`·`hermes` → `<plugin>/assets/vault`). Antigravity·Codex·Hermes 플러그인은 설치 시 `claude/scripts`의 Node 코어를 `<plugin>/core/`로 함께 복사한다. 저장소 checkout에서 직접 실행해도 `shared/vault`를 찾아 쓴다.

## 설치

필요: Node.js 18+, Python 3.9+ (vault 도구용), Obsidian vault 폴더.

```bash
git clone <this repo> ~/personal-projects/obsidian-memory-plugin
cd ~/personal-projects/obsidian-memory-plugin
node install.mjs                  # 대화형. 이 기기에 있는 도구(Claude Code/OpenCode/Antigravity/Codex/Hermes) 모두에 설치
```

비대화형 예:

```bash
node install.mjs all --yes --vault "~/문서/agent-memory" --language Korean --device opensuse-laptop --setup-vault
node install.mjs opencode --dry-run
```

| 옵션 | 설명 |
|---|---|
| `claude` / `opencode` / `antigravity` / `codex` / `hermes` / `all` | 설치 대상 (생략 시 `~/.claude`, `~/.config/opencode`, `~/.gemini/config`, `~/.codex`, `${HERMES_HOME:-~/.hermes}` 존재 여부로 자동 선택) |
| `--vault PATH` | vault 경로 |
| `--language NAME` | vault 기록·응답 언어 |
| `--device ID` | 기기 id (agent id 기본값과 RAW 출처 표기에 사용) |
| `--claude-agent-id`, `--opencode-agent-id`, `--antigravity-agent-id`, `--codex-agent-id`, `--hermes-agent-id` | agent id 직접 지정 (기본 `<도구>-<device>`) |
| `--codex-writable-vault` | Codex 샌드박스 `writable_roots`에 vault 추가 (`~/.codex/config.toml`, 백업 후 수정) |
| `--python CMD` | Python 실행 파일 |
| `--setup-vault` | vault 구조·공용 도구 설치까지 실행 (없으면 dry-run 결과만 표시) |
| `--create-vault` | vault 폴더가 없으면 생성 |
| `--force-config` | 기존 설정값을 덮어씀 (기본은 빈 키만 채움) |
| `--dry-run`, `--yes` | 미리보기 / 질문 없이 기본값 사용 |

재실행해도 안전하다. 기존 설치본은 백업되고(`~/.claude/backups/`, `~/.config/opencode/backups-obsidian-memory/`, `~/.gemini/backups-obsidian-memory/`, `~/.codex/backups-obsidian-memory/`, `~/.hermes/backups-obsidian-memory/`), 설정 파일은 비어 있는 키만 채우며, vault의 기존 노트는 건드리지 않는다.

설치 후: Claude Code는 재시작 또는 `/reload-plugins`, OpenCode·Antigravity는 재시작 (Antigravity는 새 플러그인 폴더를 재시작해야 인식). Codex는 `/hooks`에서 obsidian-memory 훅을 검토·신뢰해야 훅이 실행된다. Hermes는 설치기가 `hermes plugins enable obsidian-memory`를 실행하므로 새 세션부터 적용된다 (gateway는 재시작).

## 설정 (기기별 값은 전부 여기에만)

스킬·명령어·문서에는 기기별 경로나 id를 적지 않는다. 런타임에 아래 설정을 읽어 세션 컨텍스트 맨 위에 주입하고, 스킬/명령어는 그 값을 참조한다.

| 도구 | 설정 파일 |
|---|---|
| Claude Code | `${CLAUDE_CONFIG_DIR:-~/.claude}/obsidian-memory.json` |
| OpenCode | `${XDG_CONFIG_HOME:-~/.config}/opencode/obsidian-memory.json` |
| Antigravity | `~/.gemini/obsidian-memory.json` |
| Codex | `${CODEX_HOME:-~/.codex}/obsidian-memory.json` |
| Hermes Agent | `${HERMES_HOME:-~/.hermes}/obsidian-memory.json` |
| 공통 override | `OBSIDIAN_MEMORY_CONFIG=<파일 경로>` |

| 키 | 환경변수 | 기본값 | 용도 |
|---|---|---|---|
| `vaultPath` | `OBSIDIAN_VAULT_PATH` | `<문서 폴더>/agent-memory` (Linux는 XDG `user-dirs.dirs` 반영 → 한글 로케일이면 `~/문서`) | vault 위치 |
| `agentId` | `OBSIDIAN_AGENT_ID` | `claude-<deviceId>` / `opencode-<deviceId>` / `antigravity-<deviceId>` / `codex-<deviceId>` / `hermes-<deviceId>` | private 폴더 `12-<agentId>/`, decision attribution |
| `deviceId` | `OBSIDIAN_DEVICE_ID` | hostname 슬러그 | RAW manifest `source_availability: local_<deviceId>`, routing 등록 |
| `language` | `OBSIDIAN_LANGUAGE` | `English` (설치기는 `$LANG`으로 추정) | vault 기록·응답 언어, vault `wiki/AGENTS.md` 생성 시 반영 |
| `python` | `OBSIDIAN_PYTHON` | `python3` (Windows `python`) | vault Python 도구 실행 |
| `maxContextChars` | `OBSIDIAN_CONTEXT_MAX_CHARS` | `20000` | 세션 시작 시 주입하는 메모리 컨텍스트 상한 |
| `privateRoot` | `OBSIDIAN_PRIVATE_ROOT` | `12-<agentId>` | private 폴더 이름 직접 지정 (보통 불필요) |

우선순위: 환경변수 > 설정 파일 > 기본값. (OpenCode는 예전 버전이 plugin storage에 저장한 vault 경로도 설정 파일 다음 순위로 읽는다.)
OpenCode의 `memory_configure vaultPath=...`는 설정 파일에 저장한다. 값 확인: Claude `memory.js status`, OpenCode `memory_configure`, Antigravity `~/.gemini/config/plugins/obsidian-memory/scripts/memory.js status`, Codex `~/.codex/plugins/obsidian-memory/scripts/memory.js status`, Hermes `/vault status` (또는 `~/.hermes/plugins/obsidian-memory/scripts/memory.js status`).

## 한 vault를 여러 기기·도구가 공유할 때

- 각 agent는 자기 `12-<agentId>/`에만 쓰고, 다른 agent 폴더는 사용자 요청 없이 읽거나 쓰지 않는다 (훅/permission으로 확인 요청).
- `12-shared/memory_decisions.md`는 append-only 공유 결정 로그.
- vault setup을 실행하면 해당 agent가 `12-shared/memory_routing.json`의 `agents`에 자동 등록된다.
- 한 기기에 두 플러그인이 다 있으면 OpenCode가 `~/.claude/skills`도 스캔하므로 `opencode/opencode.policies.jsonc` 내용을 `opencode.jsonc`에 추가한다 (설치기가 누락 시 안내).

## Proposal-first 고도화 기능

정본 Markdown과 Git은 그대로 유지하면서 별도 서버나 외부 서비스 없이 동작하는 다음 Python 도구를 제공한다. 자동 정본 재작성·벡터 DB·예약 작업은 포함하지 않는다.

| 도구 | 역할 | 기본 안전 동작 |
|---|---|---|
| `promotion.py` | immutable proposal, 승인 manifest, exact diff, stale 검사, 원자적 apply와 lifecycle | show만 읽기; approve/apply는 사용자 승인 필요 |
| `wiki_reconcile.py` | newer evidence 후보와 Wiki·index·log 갱신 제안 | support/conflict는 무쓰기, 모든 수정은 path+line+원문 인용 필요 |
| `memory_consolidate.py` | session draft→drawer→wing, decision/lesson 검토 후보 | 정본 대신 runtime proposal 생성, 원본 유지 |
| `memory_recall.py` / `memory_recall` | 승인된 메모리·Wiki의 lexical/metadata 회상 | 다른 agent private·draft·RAW·review·superseded 제외 |
| `memory_activity.py` | 내용 주소형 활동 기록, 공유 게시 제안, claim-once handoff | runtime-local 기록과 공유 정본 분리, 중복·secret·동시 append 방지 |
| `multimodal_ingest.py` | PDF·DOCX·ODT·이미지·오디오를 RAW+converted로 변환 | allow/block 경로, dry-run 무쓰기, 승인 apply, RAW 불변 |

공통 흐름은 **후보 읽기 → exact proposal → `promotion show` → 사용자 승인 → `promotion approve` → `promotion apply`**이다. proposal·approval·activity raw·claim 상태는 vault 밖 runtime에 둔다. `memory_consolidate`의 decision은 `Status: review`, lesson은 `status: draft`이므로 활성 메모리로 자동 승격되지 않는다.

자세한 명령과 외부 변환 도구 조건은 `claude/skills/obsidian-memory/references/promotion-workflows.md`에 있다. OpenCode는 독립 구현의 `memory_op`에 같은 operator 모듈을 등록하고 `memory_recall` 도구로 자신의 agent id를 강제한다.

## 업데이트

```bash
git pull && node install.mjs --yes
```

공용 Python 도구(`shared/vault/scripts`, `graph`)가 바뀌었다면 vault 쪽도 갱신: Claude `memory.js setup` → `differs` 확인 → `memory.js setup --apply --update-tools`, 또는 OpenCode `memory_setup updateTools=true apply=true`. 모든 agent에 영향이 가므로 한 번만 하면 된다.

## 개발

```bash
node --check opencode/plugins/obsidian-memory.js
for f in claude/scripts/*.js antigravity/scripts/*.js codex/scripts/*.js hermes/scripts/*.js; do node --check "$f"; done
python3 -m py_compile hermes/__init__.py
python3 -m py_compile shared/vault/scripts/*.py shared/vault/graph/*.py
# upstream 테스트: tests를 도구 옆으로 복사해서 실행
tmp=$(mktemp -d) && cp -R shared/vault/scripts "$tmp/operator" && cp -R shared/tests/operator "$tmp/operator/tests" && \
  export OBSIDIAN_MEMORY_PLUGIN_REPO="$PWD" && \
  for t in "$tmp"/operator/tests/test_*.py; do python3 "$t" >/dev/null && echo "ok $(basename "$t")"; done
```

도구별 세부 사항: `claude/README.md`, `antigravity/README.md`, `codex/README.md`, `hermes/README.md`.
