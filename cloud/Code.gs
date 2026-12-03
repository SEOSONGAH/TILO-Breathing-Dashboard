/**
 * TILO 실험 데이터 수신용 Google Apps Script.
 * 설치: 새 Google 스프레드시트 → 확장 프로그램 → Apps Script → 이 파일 내용 붙여넣기 →
 *       배포 → 새 배포 → 유형 "웹 앱", 실행 "나", 액세스 "모든 사용자" → /exec 주소를
 *       관리자 화면 1단계의 "Google Sheets" 설정에 붙여넣기.
 * 받은 묶음마다 sheet 이름의 탭에 행을 추가합니다. 열은 자동으로 늘어나며,
 * 같은 묶음(id)이 재전송되어도 한 번만 기록합니다.
 */
function doGet() {
  return json_({ ok: true, service: 'tilo', time: new Date().toISOString() });
}

function doPost(e) {
  var lock = LockService.getScriptLock();
  lock.waitLock(25000);
  try {
    var body = JSON.parse(e.postData.contents);
    var ss = SpreadsheetApp.getActiveSpreadsheet();
    var log = sheet_(ss, '_uploads');
    if (log.getLastRow() > 0) {
      var ids = log.getRange(1, 1, log.getLastRow(), 1).getValues();
      for (var i = 0; i < ids.length; i++) if (ids[i][0] === body.id) return json_({ ok: true, duplicate: true });
    }
    var sh = sheet_(ss, String(body.sheet || 'misc'));
    var rows = body.rows || [];
    var headers = sh.getLastColumn() > 0 ? sh.getRange(1, 1, 1, sh.getLastColumn()).getValues()[0] : [];
    rows.forEach(function (r) { Object.keys(r).forEach(function (k) { if (headers.indexOf(k) < 0) headers.push(k); }); });
    if (headers.length) sh.getRange(1, 1, 1, headers.length).setValues([headers]);
    var values = rows.map(function (r) {
      return headers.map(function (h) {
        var v = r[h];
        if (v === undefined || v === null) return '';
        return typeof v === 'object' ? JSON.stringify(v) : v;
      });
    });
    if (values.length) sh.getRange(sh.getLastRow() + 1, 1, values.length, headers.length).setValues(values);
    log.appendRow([body.id, new Date(), body.sheet, values.length]);
    return json_({ ok: true, rows: values.length });
  } catch (err) {
    return json_({ ok: false, error: String(err) });
  } finally {
    lock.releaseLock();
  }
}

function sheet_(ss, name) { return ss.getSheetByName(name) || ss.insertSheet(name); }
function json_(obj) { return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON); }
