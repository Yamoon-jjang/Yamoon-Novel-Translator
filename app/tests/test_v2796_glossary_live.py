import json, shutil, sys
from unittest.mock import patch
import pytest

from PySide6.QtWidgets import QApplication, QTableWidgetItem, QMessageBox, QLineEdit, QDialog
from PySide6.QtCore import QTimer, Qt
from novel_translator import translation_settings as settings, common_terms
from novel_translator.ui import main_window as ui, advanced_dialog as advanced
from novel_translator.chunking import Paragraph

@pytest.fixture(scope='module')
def app(): return QApplication.instance() or QApplication([])

@pytest.fixture
def w(app,tmp_path):
    cfg=tmp_path/'config';shutil.copytree(ui.CONFIG_DIR,cfg)
    c=json.loads((cfg/'app.json').read_text(encoding='utf-8')); c['auto_extract_terms']=False
    (cfg/'app.json').write_text(json.dumps(c,ensure_ascii=False),encoding='utf-8')
    with patch.object(ui,'CONFIG_DIR',cfg),patch.object(settings,'CONFIG_DIR',cfg),patch.object(advanced,'CONFIG_DIR',cfg),patch.object(ui,'DATA_DIR',tmp_path/'data'):
        win=ui.MainWindow(); win.show(); yield win; win.close()

def fill(w,rows):
    w._term_internal_edit=True
    for a,b in rows:
        r=w.term_table.rowCount(); w.term_table.insertRow(r); w.term_table.setItem(r,0,QTableWidgetItem(a)); w.term_table.setItem(r,1,QTableWidgetItem(b))
    w._term_internal_edit=False

def edit(w,row,col,text):
    t=w.term_table; idx=t.model().index(row,col); ed=QLineEdit(); ed.setText(text)
    t.itemDelegate().setModelData(ed,t.model(),idx)

def test_dup_source_blocked_and_fix(w,app):
    fill(w,[('陳東','진동'),('喪屍','좀비'),('新','')])
    clicked=[]
    def press(which):
        b=w._term_dup_box; btn=[x for x in b.buttons() if x.text()==which][0]; clicked.append(b.text()); btn.click()
    QTimer.singleShot(50,lambda: press('기존 줄 고치기'))
    edit(w,2,0,'陳東'); app.processEvents(); app.processEvents()
    assert w.term_table.item(2,0).text()=='新'            # not committed
    assert '1번째 줄' in clicked[0] and '진동' in clicked[0]
    assert w.term_table.currentRow()==0 and w.term_table.currentColumn()==1
    QTimer.singleShot(50,lambda: press('취소'))
    edit(w,2,0,'喪屍'); app.processEvents()
    assert w.term_table.item(2,0).text()=='新'
    edit(w,2,0,'天龍號'); assert w.term_table.item(2,0).text()=='天龍號'   # new source still commits
    edit(w,0,0,'陳東'); assert w.term_table.item(0,0).text()=='陳東'       # same text: no warning
    assert not w._term_conflicts()

def test_common_only_note(w,app):
    common_terms.add(w.pm.active.source_language,{'葉凡':'엽범'},ui.DATA_DIR)
    fill(w,[('x','')]); edit(w,0,0,'葉凡')
    assert w.term_table.item(0,0).text()=='葉凡' and '엽범' in w.status.text()

def test_common_dialog_add_sort(w,app):
    lang=w.pm.active.source_language
    common_terms.add(lang,{'張三豐':'장삼풍','李莫愁':'이막수','王語嫣':'왕어언'},ui.DATA_DIR)
    w.source_text='張無忌說話。張無忌走了。'
    steps=[]
    def run():
        d=w._common_dialog
        from PySide6.QtWidgets import QPushButton, QTableWidget
        tb=d.findChild(QTableWidget)
        tb.horizontalHeader().sectionClicked.emit(1)
        steps.append([tb.item(r,1).text() for r in range(tb.rowCount())])
        tb.horizontalHeader().sectionClicked.emit(1)
        steps.append([tb.item(r,1).text() for r in range(tb.rowCount())])
        tb.horizontalHeader().sectionClicked.emit(0)
        steps.append([tb.item(r,1).text() for r in range(tb.rowCount())])
        add=[b for b in d.findChildren(QPushButton) if b.text()=='용어 추가'][0]
        def form(a,b,then):
            f,ea,eb=w._common_add_form; ea.setText(a); eb.setText(b); QTimer.singleShot(30,then); f.accept()
        def yes():
            m=app.activeModalWidget()
            if isinstance(m,QMessageBox): steps.append(m.text()); m.button(QMessageBox.Yes).click()
        def cancel_dup():
            b=w._common_dup_box; steps.append(b.text()); [x for x in b.buttons() if x.text()=='취소'][0].click()
        QTimer.singleShot(30,lambda: form('張無忌','장무기',yes)); add.click(); app.processEvents()
        steps.append([tb.item(r,0).text() for r in range(tb.rowCount())])
        QTimer.singleShot(30,lambda: form('李莫愁','이모수',cancel_dup)); add.click(); app.processEvents()
        steps.append(tb.rowCount())
        d.grab().save(str(ui.DATA_DIR.parent/'common_dialog.png'))
        d.accept()
    QTimer.singleShot(100,run); w._open_common_terms()
    assert steps[0]==['왕어언','이막수','장삼풍'] and steps[1]==['장삼풍','이막수','왕어언'] and steps[2]==steps[1]
    assert '2번 나옵니다' in steps[3] and '張無忌' in steps[4]
    assert '이미 있습니다' in steps[5] and steps[6]==4
    assert w._terms().get('張無忌')=='장무기'
    assert common_terms.load(lang,ui.DATA_DIR).get('張無忌')=='장무기'
    assert common_terms.load(lang,ui.DATA_DIR).get('李莫愁')=='이막수'

def test_live_view_keeps_source_gaps(w,app):
    from novel_translator.ui.worker import TranslationWorker as W
    paras=[Paragraph(1,'第一章','\n\n'),Paragraph(2,'甲','\n'),Paragraph(3,'乙','\n\n'),Paragraph(4,'丙','\n')]
    obj=W.__new__(W); obj._front={}
    txt=W._live_lines(obj,paras,{1:'제1장',2:'가',3:'나',4:'다'})
    assert txt=='제1장\n\n가\n나\n\n다\n'
    w._preview_mode='result'; w._live_started=False
    w.on_chunk_translated(1,2,txt); w.on_chunk_translated(2,2,'라\n\n')
    body=w._result_text.split('제1장',1)[1]
    assert body=='\n\n가\n나\n\n다\n라'
    assert w.preview.toPlainText().endswith('제1장\n\n가\n나\n\n다\n라')

def test_term_checks_fragments_and_raw_reading():
    from novel_translator import term_checks as tc
    text=('天龍號出發了。巨龍號也來了。天龍號很大。巨龍號很快。'*3+'陳東說好。陳東走了。陳東笑了。陳東來了。陳東看著。陳東坐下。'
          +'二十萬大軍。三萬大軍。十萬大軍。喪屍領主出現了。喪屍很多。林雨晴和陳東。向林雨晴說。林雨晴笑了。')
    pack={'喪屍':'좀비','領主':'영주','異能':'이능력 / 초능력 / 이능(세계관)'}
    terms={'龍號':'용호','天龍號':'천룡호','陳東說':'진동이 말하기를','陳東':'진동','萬大軍':'만대군',
           '喪屍領主':'상시령주','林雨晴':'임우청','雪獸領主':'설수령주','異能者':'이능자'}
    kept,frag,raw=tc.filter_terms(terms,text,'zh',pack)
    assert set(frag)=={'龍號','陳東說','萬大軍'}
    assert set(raw)=={'喪屍領主'}
    assert {'天龍號','陳東','林雨晴','雪獸領主','異能者'}<=set(kept)
    k2,f2,r2=tc.filter_terms(terms,text,'en',pack)
    assert k2==terms and not f2 and not r2          # English: unchanged
    assert tc.raw_reading('喪屍王','좀비왕',pack) is None
