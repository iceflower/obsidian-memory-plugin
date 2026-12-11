# obsidian-memory (OpenAI Codex plugin)

Codex CLI / 데스크톱용 obsidian-memory 플러그인. 설치: 저장소 루트에서 `node install.mjs codex` → Codex에서 `/hooks` 열어 obsidian-memory 훅 신뢰.
설정 `${CODEX_HOME:-~/.codex}/obsidian-memory.json`, CLI `node ~/.codex/plugins/obsidian-memory/scripts/memory.js status`.

## 설치 방식

Codex의 전역 사용자 스킬 위치는 `~/.agents/skills` 하나뿐이고, 이 폴더는 다른 에이전트(Claude 등)와 공유·동기화되기 쉽다. 그래서 스킬과 훅을 플러그인 하나로 묶어 개인 marketplace로 설치한다 (스킬은 `obsidian-memory:<skill>`로 이름공간이 붙는다).

1. 설치기가 `codex/` + 코어(`claude/scripts`) + `shared/vault` + skill references를 `~/.codex/plugins/obsidian-memory/`에 스테이징
2. 개인 marketplace `~/.agents/plugins/marketplace.json`(없으면 `personal`로 생성)에 등록 — `source.path`는 홈 기준 `./` 상대경로
3. `codex plugin add obsidian-memory@<marketplace>` → `~/.codex/plugins/cache/<marketplace>/obsidian-memory/<version>/`에 설치
4. 훅은 신뢰 전까지 실행되지 않는다 → Codex `/hooks`에서 검토·신뢰

## 훅 (`hooks/hooks.json`, 명령은 `$PLUGIN_ROOT` 기준)

| 이벤트 | 스크립트 | 동작 |
|---|---|---|
| SessionStart | `session-start.js` | 메모리 컨텍스트를 developer context로 주입 (`additionalContextLimit` 20000) |
| PreToolUse(`Bash`, `apply_patch`) | `guard.js` | 보호 경로면 **deny** + 사유. Codex PreToolUse는 `ask`를 지원하지 않는다(훅 실패로 처리되고 도구가 실행됨) |
| UserPromptSubmit / PostToolUse / Stop / PreCompact / SessionEnd | `record.js` | 자체 세션 로그(`$PLUGIN_DATA`)에 프롬프트·명령·패치 파일 기록 → 초안 갱신. `git push` 후에는 PostToolUse `additionalContext`로 리마인더 |

transcript는 Codex 문서상 안정 인터페이스가 아니라서 파싱하지 않는다. `apply_patch` 경로는 패치 본문의 `*** Add/Update/Delete File:`, `*** Move to:` 줄에서 뽑는다.

## 샌드박스

vault는 보통 작업 공간 밖이라 모델이 `memory.js`로 쓸 때 샌드박스 승인이 필요할 수 있다. 반복 승인을 피하려면 `node install.mjs codex --codex-writable-vault` (vault를 `sandbox_workspace_write.writable_roots`에 추가). `writable_roots`는 `workspace-write` 모드에만 적용된다 (`codex exec`의 기본값은 `read-only`라서 `-s workspace-write`가 필요). 훅 자체는 샌드박스 밖에서 실행된다.
