"""구글 문서 생성 호출이 일시 오류 때 다시 시도하도록 num_retries 를 넘기는지 확인.

배경: 2026-12-28 주간 보고서가 드라이브 files.create 의 503(Transient failure) 한 번에
문서를 못 만들고, 문서 주소가 없어 구독자 메일까지 건너뛰었다.
googleapiclient 의 execute(num_retries=N) 는 5xx·429 를 간격을 늘려 가며 다시 보낸다.
"""
import news_engine
import trend_analyzer


class _Req:
    def __init__(self, calls, name, result):
        self.calls, self.name, self.result = calls, name, result

    def execute(self, num_retries=0):
        self.calls.append((self.name, num_retries))
        return self.result


class _Files:
    def __init__(self, calls):
        self.calls = calls

    def create(self, **kwargs):
        return _Req(self.calls, 'files.create', {'id': 'doc123'})


class _Perms:
    def __init__(self, calls):
        self.calls = calls

    def create(self, **kwargs):
        return _Req(self.calls, 'permissions.create', {})


class _Drive:
    def __init__(self, calls):
        self.calls = calls

    def files(self):
        return _Files(self.calls)

    def permissions(self):
        return _Perms(self.calls)


class _Documents:
    def __init__(self, calls):
        self.calls = calls

    def batchUpdate(self, **kwargs):
        return _Req(self.calls, 'documents.batchUpdate', {})


class _Docs:
    def __init__(self, calls):
        self.calls = calls

    def documents(self):
        return _Documents(self.calls)


def test_trend_report_doc_calls_retry_on_transient_errors(monkeypatch):
    calls = []
    monkeypatch.setattr(news_engine, 'get_google_docs_service', lambda: (_Docs(calls), _Drive(calls)))
    monkeypatch.setattr(news_engine, 'REPORT_FOLDER_ID', 'folder', raising=False)

    doc_url, _ = trend_analyzer.generate_trend_report_doc({}, 'weekly')

    assert doc_url == 'https://docs.google.com/document/d/doc123/edit'
    names = [name for name, _ in calls]
    assert names == ['files.create', 'documents.batchUpdate', 'permissions.create']
    assert all(n == trend_analyzer.GOOGLE_API_RETRIES for _, n in calls)
    assert trend_analyzer.GOOGLE_API_RETRIES >= 3
