from __future__ import annotations
import sys
from pathlib import Path
from PySide6.QtWidgets import QApplication, QMessageBox
from .runtime_audit import validate_resources

def _pdf_round_trip() -> tuple[bool, str]:
    """Packaged PDF/EPUB parts: write a reading PDF (Qt, Korean font) and EPUB, then read both back."""
    import tempfile, re
    try:
        from .pdf_export import write_reading_pdf
        from .pdf_text import extract_pdf_text
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / '자체점검.ko.pdf'
            body = '\n\n'.join(f'야문번역점검문단{i}입니다.' for i in range(12))
            pages = write_reading_pdf(out, '제1장 시작\n\n' + body + '\n\n제2장 끝\n\n' + body, '자체 점검')
            text = re.sub(r'\s+', '', extract_pdf_text(out).text)
            # Pages read by helper processes (long PDFs) must work in the packaged program
            # and give exactly the text of reading them one by one.
            from .pdf_text import read_pdf_pages, _pages_parallel
            single, _n = read_pdf_pages(out, workers=1)
            helpers = _pages_parallel(out, len(single), 2, strict=True)
            if [v for _ok, v in helpers] != single:
                return False, 'PDF helper-process page text mismatch'
            if pages < 2 or '야문번역점검문단11입니다.' not in text or '제2장' not in text:
                return False, f'PDF round trip text mismatch (pages={pages})'
            from .epub_export import write_reading_epub
            from .epub_text import extract_epub_text
            epub = Path(d) / '자체점검.ko.epub'
            sections = write_reading_epub(epub, '제1장 시작\n\n' + body + '\n\n제2장 끝\n\n' + body, '자체 점검')
            etext = extract_epub_text(epub).text
            if sections != 2 or '야문번역점검문단11입니다.' not in etext or '제2장 끝' not in etext:
                return False, f'EPUB round trip text mismatch (sections={sections})'
        return True, f'PDF=PASS pages={pages} helpers=PASS · EPUB=PASS sections={sections}'
    except Exception as e:
        return False, f'PDF/EPUB round trip failed: {type(e).__name__}: {e}'


def gui_self_test() -> tuple[bool, str]:
    """Instantiate the real Qt application and main window without entering the event loop.

    Used by the Windows portable build gate to catch missing Qt plugins/DLLs and
    import-time/UI-construction regressions that a non-GUI self-test cannot see.
    """
    try:
        from .theme import prepare_environment, force_light, install_korean_qt
        if QApplication.instance() is None: prepare_environment()
        app = QApplication.instance() or QApplication([])
        force_light(app)
        if not install_korean_qt(app):
            return False, 'GUI_SELF_TEST=FAIL\nQt Korean translation (qtbase_ko.qm) missing'
        app.setApplicationName('Novel Translator')
        app.setOrganizationName('NovelTranslator')
        issues = validate_resources()
        if issues:
            return False, 'GUI_SELF_TEST=FAIL\n' + '\n'.join('- '+x for x in issues)
        from .ui.main_window import MainWindow
        from .ui.api_dialog import ApiDialog
        from .ui.advanced_dialog import AdvancedSettingsDialog
        w = MainWindow()
        w.ensurePolished()
        if '상태 / 오류 기록' not in [w.tabs.tabText(i) for i in range(w.tabs.count())]:
            w.close()
            return False, 'GUI_SELF_TEST=FAIL\nstatus/error tab missing'
        w.on_worker_issue('self-test · API 재시도 기록')
        w.source_path = Path('selftest.txt')
        w.on_result_ready('completed', 'selftest.ko.txt', 0)
        if 'API 재시도 기록' not in w.error_view.toPlainText():
            w.close()
            return False, 'GUI_SELF_TEST=FAIL\ncompleted job erased diagnostics'
        # Construct the real multi-provider API settings UI too. No network call is
        # made; this catches Qt/widget/signature regressions in the packaged EXE.
        d = ApiDialog([], 'gemini-3.1-flash-lite', {'enabled':False,'model':'gpt-6.1-sol','keys':[]}, 'https://api.openai.com/v1/responses', w)
        d.ensurePolished()
        from PySide6.QtWidgets import QDialogButtonBox, QMessageBox
        english=[b.text() for bb in d.findChildren(QDialogButtonBox) for b in bb.buttons()
                 if b.text().replace('&','') in ('Save','Cancel','OK','Close','Apply')]
        mb=QMessageBox(QMessageBox.Question,'','',QMessageBox.Yes|QMessageBox.No)
        yes=mb.button(QMessageBox.Yes).text(); mb.deleteLater(); d.close()
        if english or 'Yes' in yes:
            w.close()
            return False, f'GUI_SELF_TEST=FAIL\nEnglish standard buttons: {english} {yes}'
        adv=AdvancedSettingsDialog(w); adv.ensurePolished(); adv.close()
        app.processEvents()
        ok_pdf, pdf_note = _pdf_round_trip()
        if not ok_pdf:
            w.close()
            return False, 'GUI_SELF_TEST=FAIL\n' + pdf_note
        title = w.windowTitle()
        w.close()
        app.processEvents()
        return True, f'GUI_SELF_TEST=PASS\nwindow={title}\n{pdf_note}'
    except Exception as e:
        return False, f'GUI_SELF_TEST=FAIL\n{type(e).__name__}: {e}'

def main():
    from .theme import prepare_environment, force_light, install_korean_qt
    prepare_environment()
    app=QApplication(sys.argv)
    force_light(app)   # the UI is designed for light colours; never follow Windows dark mode
    install_korean_qt(app)   # 예/아니요/확인/저장… for Qt's standard buttons (English stays only if missing)
    app.setApplicationName('Novel Translator')
    app.setOrganizationName('NovelTranslator')
    issues=validate_resources()
    if issues:
        QMessageBox.critical(None,'시작 점검 실패','필수 파일 또는 저장 환경에 문제가 있습니다.\n\n'+'\n'.join(issues))
        return 2
    # One window at a time (v2.6): a second start — also from a renamed exe or a copied
    # program folder — brings the running window forward instead of opening another one.
    from .config import DATA_DIR
    from . import single_instance
    if not single_instance.acquire(DATA_DIR):
        if not single_instance.bring_running_window_forward(DATA_DIR):
            QMessageBox.information(None,'야문 Novel Translator',
                '야문 Novel Translator가 이미 실행 중입니다.\n\n'
                '두 창이 같은 번역 기록과 설정을 함께 쓰면 서로 덮어쓰게 되므로\n'
                '한 번에 하나만 실행됩니다. 실행 중인 창을 사용해 주세요.')
        return 0
    from .db_generation import prepare_database
    def approve_new_records():
        box = QMessageBox(QMessageBox.Warning, '번역 기록 구조 변경 안내',
            'v2.7.9.1부터 번역 기록 DB 구조가 변경됩니다.\n\n'
            '기존 완역·부분 번역 기록은 새 버전에서 이어 쓸 수 없습니다.\n'
            '기존 DB는 그대로 보존하고 별도의 새 DB를 생성합니다.\n'
            '저장된 결과 TXT, API 설정, 공용 용어집, 공통 앱 설정은 유지됩니다.\n'
            '작품별 이전 작업 자동 복원·저장 설정은 새 작업 기준으로 다시 만들어집니다.\n\n'
            '기존 번역을 계속하려면 종료하고 이전 버전을 사용하세요.')
        start = box.addButton('새 번역 기록으로 시작', QMessageBox.AcceptRole)
        cancel = box.addButton('프로그램 종료', QMessageBox.RejectRole)
        box.setDefaultButton(cancel)
        box.exec()
        return box.clickedButton() is start
    try:
        if not prepare_database(DATA_DIR, approve_new_records):
            return 0
    except Exception as exc:
        QMessageBox.critical(None, '새 번역 기록 준비 실패', '기존 DB는 변경하지 않았습니다.\n'+str(exc))
        return 2
    from .ui.main_window import MainWindow
    w=MainWindow(); w.restore_window_state(); w.show()
    single_instance.remember_window(DATA_DIR, int(w.winId()))
    # 이전 작업 이어 열기 (v2.6.8): asked once the window is on screen (only in the real program,
    # never in the self-tests, which build the window without this start).
    from PySide6.QtCore import QTimer
    QTimer.singleShot(700, w.offer_previous_work)
    # 번역 기록 DB 정밀 검사 (v2.7.0): about once a week, in the background, a while after the
    # start so it never competes with opening the first book.
    QTimer.singleShot(120_000, w.start_background_db_check)
    return app.exec()
