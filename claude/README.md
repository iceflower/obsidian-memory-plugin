# obsidian-memory (Claude Code plugin)

Obsidian vault를 Claude Code의 영구 메모리 + LLM Wiki로 사용하는 플러그인.
[kkonstvol-lab/obsidian-memory](https://github.com/kkonstvol-lab/obsidian-memory) (MIT, `LICENSE.upstream`)의 전체 레이어 — agent memory, LLM wiki(INGEST/QUERY/LINT), Graphify식 graph, operator 도구 — 를 포팅했다.
패턴 원형은 Andrej Karpathy의 LLM Wiki(X 게시물 2026-04-02, Gist `llm-wiki.md` 2026-04-04)다.
설치·설정은 저장소 루트 `README.md` 참고 (`node install.mjs claude`).

## 로딩

위치: `~/.claude/skills/obsidian-memory/` (실제 디렉토리). `obsidian-memory@skills-dir`로 자동 로드되며, 수정 후 `/reload-plugins`.
끄기: `claude plugin disable obsidian-memory@skills-dir`

설정: `${CLAUDE_CONFIG_DIR:-~/.claude}/obsidian-memory.json` (`vaultPath`, `agentId`, `deviceId`, `language`, `python`, `maxContextChars`; 우선순위 `OBSIDIAN_*` env > 파일 > 기본값). 세션 시작 컨텍스트와 `memory.js status`에 실제 값이 표시된다.

## 구성

| 경로 | 역할 |
|---|---|
| `hooks/hooks.json` | SessionStart · PreCompact · SessionEnd · PostToolUse(Bash) · PreToolUse(Write/Edit/Bash) |
| `scripts/lib.js` | 설정 로딩 (기기별 값은 전부 여기서만 결정) |
| `scripts/session-start.js`, `context.js` | 메모리 컨텍스트 + 언어 + wiki 요약 1줄 주입 |
| `scripts/autosave.js` | transcript → `12-<agentId>/session-drafts/` 초안 |
| `scripts/post-tool-use.js` | `git push` 후 메모리 갱신 리마인더 |
| `scripts/guard.js` | 다른 에이전트 private / decisions 직접 수정 / RAW 원본 덮어쓰기 / 공용 도구 수정 → ask |
| `scripts/memory.js` | CLI — memory: `status init done focus decision correction backlog search drafts context` · vault: `setup lint intake record graph retrieve recall promote gates auto-apply op` |
| `scripts/setup.js` | vault에 wiki/raw-sources/templates/12-shared 도구 설치 + routing 등록 (비파괴, 멱등) |
| `assets/vault/` | (설치 시 `shared/vault`에서 복사) vault에 설치되는 원본 |
| `skills/` | `obsidian-memory`(메모리 규칙) · `remember` · `session-summary` · `wiki` · `wiki-ingest` · `wiki-promote` · `wiki-lint` · `vault-ops` |

설정에는 `autoApply` 정책 키도 포함되며 기본값은 비활성(`enabled: false`)이다. `CLI gates`와 `CLI auto-apply`로 게이트 검사 및 자동 적용 감사/계획을 실행한다.

## Upstream 대비 변경

- **추가:** `wiki_lint.py`(upstream엔 LINT 절차만 있고 스크립트 없음), `raw_intake.py`(sha256·manifest·conflict 판정), `wiki_review.py`(의미 점검 후보 — 새 근거보다 오래된 페이지·비대 페이지·한계 섹션 없음·약한 링크, 읽기 전용), `setup.js`, Claude Code hooks/skills.
- **유니코드 대응:** graph slug/tag/토큰화를 라틴·키릴 → 유니코드(한글 등)로 확장. 보고서 문구 러시아어 → 한국어.
- **Obsidian 호환:** `[[folder/page]]` 경로형 wikilink 해석, `AGENTS.md` graph 제외, 템플릿의 파일명 중복 H1 제거.
- **Python 3.9 호환:** graph 스크립트에 `from __future__ import annotations`.
- **기기 독립:** 경로·agent id·언어·python·기기 id를 설정으로 분리, 스킬은 설정값만 참조.
