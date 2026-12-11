# obsidian-memory-plugin

Obsidian 보관소(vault)를 AI 코딩 에이전트의 영구 메모리이자 LLM Wiki로 쓰게 해 주는 플러그인 모음이다. Claude Code, OpenCode, Google Antigravity, OpenAI Codex, Hermes Agent, OMO native를 지원하며 필요한 런타임만 골라 설치할 수 있다. 여섯 플러그인은 같은 보관소, 공용 운영 도구, 같은 규칙(`wiki/AGENTS.md`)을 공유한다.

## 해결하려는 문제

에이전트는 세션이 끝나면 대화 내용을 잊는다. 이 플러그인은 하던 일, 사용자와 합의한 결정, 반복하지 말아야 할 실수를 보관소의 Markdown 파일에 남기고 다음 세션에서 관련 내용을 다시 읽어 들인다. 문서·PDF·웹 글에서 얻은 지식은 출처와 함께 LLM Wiki에 축적해 작업 메모리와 구분한다.

## 주요 기능

- 세션 시작 시 작업 현황, 공유 결정, 최근 교정 기록, 검토를 마친 교훈을 문맥으로 주입
- 압축(compaction) 전후와 세션 종료 시 세션 초안 저장. 초안은 정본이 아니며 검토한 뒤 정본으로 옮긴다
- 메모리 기록 CLI와 OpenCode용 `memory_*` 도구, 에이전트별 개인 폴더와 공유 폴더 분리
- 다른 에이전트의 개인 폴더, 공유 결정 로그, RAW 원본의 무단 변경을 감지하는 보호 훅. 런타임에 따라 확인을 요청하거나 변경을 거부
- LLM Wiki의 INGEST(수집·변환·요약), PROMOTE(메모리의 결정·실수·작업 발견을 본류 위키·`wiki/wings/`·잠금 `wiki/drawers/`로 승격), QUERY(근거 확인·답변), LINT(구조 점검), RECONCILE(새 근거 반영 제안), GRAPH(링크 그래프)
- Markdown·텍스트뿐 아니라 PDF, DOCX·ODT, 이미지, 오디오를 RAW와 변환본으로 준비하는 수집 도구
- 정본 변경 운영 도구의 제안 우선(proposal-first) 흐름: 변경 제안 → 사용자 승인 → 적용
- 설정 `autoApply`로 켜는 자동 반영(기본 꺼짐): 조건을 통과한 자기 제안의 자동 적용, 기준을 넘긴 교훈의 자동 활성화(`(auto)` 표시), 회상 후보의 세션 문맥 주입. 모든 결정은 감사 기록에 남고 되돌릴 수 있다
- 여러 기기 사이 인계 잠금: 동기화되는 보관소 안 기기별 잠금 파일(`12-shared/locks/`)로 인계를 한 번만 가져가게 한다. 동기화 전 동시 획득은 동기화 뒤 `verify`로 판정한다
- RAW 수신함 분류·가져오기, 출처 검증, 커밋 전 RAW 검사, 전체 릴리스 게이트(`gates`) 같은 운영 점검 도구

## 빠른 시작

Node.js 18 이상, Python 3.9 이상, Obsidian 보관소로 쓸 폴더가 필요하다. PDF와 이미지 변환에는 각각 `pdftotext`, `tesseract`가 필요하고 오디오 변환에는 `--audio-converter`를 지정해야 한다.

```bash
git clone https://github.com/iceflower/obsidian-memory-plugin.git ~/personal-projects/obsidian-memory-plugin
cd ~/personal-projects/obsidian-memory-plugin
node install.mjs all --yes --vault "~/Documents/agent-memory" --language Korean --device macbook --setup-vault
```

저장소를 clone하거나 위키를 열 때는 읽기 권한이 있는 GitHub 계정으로 인증해야 한다. 모든 런타임에 설치하지 않으려면 `all` 대신 `claude`, `opencode`, `antigravity`, `codex`, `hermes`, `omo` 중 필요한 대상을 지정한다. `node install.mjs`만 실행하면 대화형으로 설치한다.

`--setup-vault`를 빼면 보관소 설정은 실제로 적용되지 않고 dry-run 결과만 표시된다. 재설치할 때 백업 범위는 런타임과 파일 종류에 따라 다르다. 설정 파일은 빈 키만 채우며 보관소의 기존 노트는 덮어쓰지 않는다.

설치 후 Claude Code는 다시 시작하거나 `/reload-plugins`를 실행하고 OpenCode와 Antigravity는 다시 시작한다. Codex는 `/hooks`에서 obsidian-memory 훅을 신뢰해야 한다. Hermes Agent는 새 세션부터 적용하며 gateway를 쓰면 재시작한다. OMO는 다시 시작하거나 `/reload`를 실행한다.

업데이트는 `git pull && node install.mjs --yes`로 실행한다. 공용 Python 도구가 바뀌었다면 보관소에 설치된 도구도 별도로 갱신해야 한다.

## 문서

상세 문서는 [프로젝트 위키](https://github.com/iceflower/obsidian-memory-plugin/wiki)에 다음과 같이 나눠 정리한다.

| 문서 | 내용 |
|---|---|
| [에이전트 메모리 개념](https://github.com/iceflower/obsidian-memory-plugin/wiki/에이전트-메모리-개념) | 에이전트 메모리의 종류와 저장 방식 |
| [LLM Wiki 개념](https://github.com/iceflower/obsidian-memory-plugin/wiki/LLM-Wiki-개념) | Karpathy의 LLM Wiki 패턴과 이 플러그인의 구현 |
| [보관소 구조](https://github.com/iceflower/obsidian-memory-plugin/wiki/보관소-구조) | 폴더 구성, 페이지 유형, 머리말(frontmatter), Git 정책 |
| [기능 상세](https://github.com/iceflower/obsidian-memory-plugin/wiki/기능-상세) | 훅, CLI, 위키 작업, 그래프, 운영 도구, 보호 장치 |
| [제안 우선 작업 흐름](https://github.com/iceflower/obsidian-memory-plugin/wiki/제안-우선-작업-흐름) | 변경 제안·승인·적용, 회상, 활동 기록, 다중 형식 수집 |
| [런타임별 통합](https://github.com/iceflower/obsidian-memory-plugin/wiki/런타임별-통합) | 여섯 런타임의 훅 규격과 동작 차이 |
| [설치와 설정](https://github.com/iceflower/obsidian-memory-plugin/wiki/설치와-설정) | 전체 설치 옵션, 설정 파일과 키, 보관소 공유, 업데이트 |
| [개발 가이드](https://github.com/iceflower/obsidian-memory-plugin/wiki/개발-가이드) | 저장소 구조, 코어 공유 방식, 검사와 테스트 |

런타임별 세부 사항은 [Claude Code](claude/README.md), [OpenCode](opencode/README.md), [Antigravity](antigravity/README.md), [Codex](codex/README.md), [Hermes Agent](hermes/README.md), [OMO](omo/README.md) 안내에 있다.

## 출처와 라이선스

- 원본: [kkonstvol-lab/obsidian-memory](https://github.com/kkonstvol-lab/obsidian-memory) (MIT, `LICENSE.upstream`)
- 패턴 원형: Andrej Karpathy의 LLM Wiki — X 게시물 「LLM Knowledge Bases」(2026-04-02, https://x.com/karpathy/status/2039805659525644595)와 Gist [`llm-wiki.md`](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f)(2026-04-04)

> upstream README Credits는 핵심 패턴을 "Tobi Lutke's LLM Wiki idea"로 적었지만 이를 뒷받침하는 자료는 찾지 못했다. Tobi Lütke는 Karpathy Gist가 추천한 검색 도구 [qmd](https://github.com/tobi/qmd)의 저자다. 이 포트는 패턴 출처를 Karpathy로 표기한다.
