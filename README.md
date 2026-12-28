# knowledge-graph-client

Obsidian Vault의 Markdown 노트를 검사하고, 수집함에 적은 메모를 정해진 형식의 노트로 정리하는 로컬 도구다. 네트워크와 AI를 쓰지 않는다.

## 설치

Python 3.9 이상이 필요하다.

```bash
python3 -m venv .venv
.venv/bin/pip install -U pip
.venv/bin/pip install -e '.[dev]'
git config core.hooksPath .githooks   # 커밋 전에 개인 노트와 토큰이 섞였는지 검사
export KG_VAULT="$HOME/내-vault"       # Local 또는 Sync 폴더가 들어 있는 곳
```

## 사용

| 명령 | 하는 일 |
|---|---|
| `.venv/bin/kg check` | `Local/`과 `Sync/`의 노트를 검사한다. 파일을 바꾸지 않는다. |
| `.venv/bin/kg intake` | 수집함(`Local/Inbox/`, `Sync/Inbox/`) 메모가 어떻게 바뀔지 보여준다. 저장하지 않는다. |
| `.venv/bin/kg intake --apply` | 원본을 백업하고 저장한다. 파일 위치와 이름은 그대로 둔다. |
| `.venv/bin/kg restore Local/Inbox/메모.md` | 정리하기 전 내용으로 되돌린다. |

종료 코드는 정상 0, 오류나 보류가 있으면 1, 실행할 수 없으면 2다.

## 노트 형식

- 맨 위 YAML 속성: `schema_version`, `id`, `type`, `kind`, `domains`, `context_ids`, `aliases`, `ai`, `publication_candidate`
- 제목(`#`) 하나와 `## 원문`, `## 내 기록`, `## 참조`, `## AI 제안` 네 구역
- `type/kind`: `record/capture`, `record/study`, `record/decision`, `record/experiment`, `knowledge/concept`, `context/project`

형식 외에 중복 ID, 끊어지거나 여러 곳을 가리키는 링크, 잘못된 관계(`- STUDIES [[n-id|이름]]`)를 찾는다. 코드 안의 제목과 링크, AI 제안 구역의 링크는 세지 않는다.

## 지키는 것

- 이미 ID가 있는 파일은 고치지 않는다. 여러 번 실행해도 노트가 늘거나 ID가 바뀌지 않는다.
- 메모의 글자는 `원문`에 그대로 남는다. 구역과 겹치지 않도록 제목 단계만 내리고 앞뒤의 빈 줄을 뺀다.
- 원본은 Vault 밖(`~/.knowledge-graph-client/backups`)에 저장한다. 자동으로 지우지 않는다.
- 읽은 뒤 저장하기 전에 파일이 바뀌었으면 저장하지 않는다. 정리한 뒤 편집한 파일은 되돌리지 않는다.
- YAML이 깨졌거나 구역이 일부만 있는 메모는 추측하지 않고 이유와 함께 보류한다.
- 작성일을 추정하지 않으므로 `created_on`은 자동으로 채우지 않는다.

## 테스트

```bash
.venv/bin/python -m pytest
```

테스트에는 가짜 메모만 쓴다. `tests/cases/intake.json`은 서버 변환기와 결과를 맞추기 위한 공통 사례다.
