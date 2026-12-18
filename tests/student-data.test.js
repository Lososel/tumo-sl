// Run: node --test tests/*.test.js
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const S = require('../js/student-data.js');

test('properCase formats names in Title Case', () => {
  assert.strictEqual(S.properCase('БАТЫРЖАН НҰРАЛИ АМАНГЕЛДІҰЛЫ'), 'Батыржан Нұрали Амангелдіұлы');
  assert.strictEqual(S.properCase('  мейрбек   елнур БЕРІКҰЛЫ '), 'Мейрбек Елнур Берікұлы');
  assert.strictEqual(S.properCase('анна-мария'), 'Анна-Мария');
  assert.strictEqual(S.properCase('DANA TELZHAN (+dana kurak)'), 'Dana Telzhan (+Dana Kurak)');
  assert.strictEqual(S.properCase(''), '');
  assert.strictEqual(S.properCase(null), '');
});

test('normalizeTime maps start times and dashes to slots', () => {
  assert.strictEqual(S.normalizeTime('10:30'), '10:30-12:30');
  assert.strictEqual(S.normalizeTime('14:30 – 16:30'), '14:30-16:30');
  assert.strictEqual(S.normalizeTime('16.30'), '16:30-18:30');
});

test('fromJson accepts positional rows and title-cases names', () => {
  const recs = S.fromJson({ students: [
    ['ШОШАЕВ АЛДИЯР', 'Понедельник', '10:30-12:30', 'GULNAZ', 'nazym', 'Самообучение'],
    ['', 'Вторник', '10:30-12:30', '', '', ''],
  ] });
  assert.strictEqual(recs.length, 1);
  assert.deepStrictEqual(recs[0], {
    n: 'Шошаев Алдияр', d: 'Понедельник', t: '10:30-12:30', c: 'Gulnaz', ex: 'Nazym',
    stage: 'Самообучение', email: '', room: '', status: '', stream: '', workshops: []
  });
});

test('fromCsv maps Google Sheets headers, quotes and email column', () => {
  const csv = '﻿ФИО,День SL,Время,Новый коуч SL,ex-Coach,Почта TUMO ученика\r\n' +
    '"ТҮЛЕУ НҰРАЙ АЗАМАТҚЫЗЫ",четверг,14:30,Almas,"Gulim, Elmira",Nurai.Tuleu@tumo.kz\r\n' +
    ',,,,,\r\n';
  const recs = S.fromCsv(csv);
  assert.strictEqual(recs.length, 1);
  assert.deepStrictEqual(recs[0], {
    n: 'Түлеу Нұрай Азаматқызы', d: 'Четверг', t: '14:30-16:30', c: 'Almas', ex: 'Gulim, Elmira',
    stage: 'Самообучение', email: 'nurai.tuleu@tumo.kz', room: '', status: '', stream: '', workshops: []
  });
});

test('fromCsv rejects a sheet without a name column', () => {
  assert.throws(() => S.fromCsv('a,b\n1,2\n'), /ФИО/);
});

test('loadStudents falls back to the next source and bypasses cache', async () => {
  const calls = [];
  const fakeFetch = async (url, opts) => {
    calls.push([url, opts.cache]);
    if (url === 'sheet.csv') return { ok: false, status: 500 };
    return { ok: true, headers: { get: () => 'application/json' }, text: async () => '[["иван петров","Вторник","10:30-12:30","almas","almas"]]' };
  };
  const { records, source } = await S.loadStudents(['', 'sheet.csv', 'data/students.json'], fakeFetch);
  assert.strictEqual(source, 'data/students.json');
  assert.strictEqual(records[0].n, 'Иван Петров');
  assert.deepStrictEqual(calls, [['sheet.csv', 'no-store'], ['data/students.json', 'no-store']]);
});

test('loadStudents rejects when every source fails', async () => {
  await assert.rejects(S.loadStudents(['x'], async () => ({ ok: false, status: 404 })), /404/);
});

test('data/students.json parses and every name is already in Title Case', () => {
  const text = fs.readFileSync(path.join(__dirname, '..', 'data', 'students.json'), 'utf8');
  const raw = JSON.parse(text).students;
  const recs = S.parseStudents(text, 'application/json');
  assert.ok(recs.length > 1000);
  assert.strictEqual(recs.length, raw.length);
  raw.forEach(r => {
    assert.strictEqual(r[0], S.properCase(r[0]), r[0]);
    assert.strictEqual(r[3], S.properCase(r[3]), r[3]);
  });
});

test('search: first name and last name, 3+ letters each, any order', () => {
  const recs = ['Батыржан Нұрали Амангелдіұлы', 'Батырхан Ахметов', 'Ерлан Батыров', 'Амина Сейтказы']
    .map(n => ({ n }));
  const names = q => S.searchStudents(recs, q).results.map(r => r.n);
  assert.strictEqual(S.searchStudents(recs, 'Бат').status, 'short');      // one word is not enough
  assert.strictEqual(S.searchStudents(recs, 'Батыржан').status, 'short');
  assert.deepStrictEqual(names('Бат Ама'), ['Батыржан Нұрали Амангелдіұлы']);
  assert.deepStrictEqual(names('Бат Ерл'), ['Ерлан Батыров']);
  assert.deepStrictEqual(names('ама бат'), ['Батыржан Нұрали Амангелдіұлы']);
  assert.deepStrictEqual(names('ахметов батырхан'), ['Батырхан Ахметов']);
  assert.deepStrictEqual(names('Бат Бат'), []); // two words can't both use the same name word
  assert.strictEqual(S.searchStudents(recs, 'Ба').status, 'short');
  assert.strictEqual(S.searchStudents(recs, 'Ба Ам').status, 'short');
  assert.strictEqual(S.searchStudents(recs, 'Ба Ама').status, 'short');  // "Ба" is too short
  assert.strictEqual(S.searchStudents(recs, 'Xyz Abc').status, 'none');
});

test('search: a 1–2 letter surname counts when typed in full', () => {
  const recs = ['Ан Тамирлан Александрович', 'Анаров Тамирлан', 'Тё Даниял Эдуардович', 'Дмитрий Ли'].map(n => ({ n }));
  const names = q => S.searchStudents(recs, q).results.map(r => r.n);
  assert.deepStrictEqual(names('Тамирлан Ан'), ['Ан Тамирлан Александрович']);
  assert.deepStrictEqual(names('ан там'), ['Ан Тамирлан Александрович']);
  assert.deepStrictEqual(names('Те Даниял'), ['Тё Даниял Эдуардович']);
  assert.deepStrictEqual(names('Ли Дмитрий'), ['Дмитрий Ли']);
  assert.strictEqual(S.searchStudents(recs, 'Ан Ли').status, 'short'); // still needs one 3+ letter word
});

test('search: Kazakh and Russian letters are interchangeable', () => {
  const recs = ['Нұртас Бердікұл', 'Әлихан Сәкенов', 'Ғалия Қасымова', 'Өмірзақ Үсенов', 'Ілияс Шоқан', 'Артём Йорданов']
    .map(n => ({ n }));
  const first = q => (S.searchStudents(recs, q).results[0] || {}).n;
  assert.strictEqual(first('нуртас берд'), 'Нұртас Бердікұл');
  assert.strictEqual(first('БЕРДИКУЛ НУРТАС'), 'Нұртас Бердікұл');
  assert.strictEqual(first('Нұр Бер'), 'Нұртас Бердікұл');
  assert.strictEqual(first('алихан сак'), 'Әлихан Сәкенов');   // ә ~ а
  assert.strictEqual(first('элихан сак'), 'Әлихан Сәкенов');   // ә ~ э/е
  assert.strictEqual(first('секенов али'), 'Әлихан Сәкенов');  // ә ~ е
  assert.strictEqual(first('галия касым'), 'Ғалия Қасымова');
  assert.strictEqual(first('омир усен'), 'Өмірзақ Үсенов');
  assert.strictEqual(first('илияс шок'), 'Ілияс Шоқан');
  assert.strictEqual(first('шокан илияс'), 'Ілияс Шоқан');
  assert.strictEqual(first('артем иорд'), 'Артём Йорданов');
});

test('search: whole-word matches first; more than 3 matches is "too many"', () => {
  const recs = ['Батырхан Ахмедов', 'Батыржан Ахметов', 'Баты Ахметова'].map(n => ({ n }));
  const res = S.searchStudents(recs, 'баты ахм');
  assert.strictEqual(res.status, 'ok');
  assert.deepStrictEqual(res.results.map(r => r.n), ['Баты Ахметова', 'Батыржан Ахметов', 'Батырхан Ахмедов']);
  const four = recs.concat([{ n: 'Батыр Ахметжанов' }]);
  assert.deepStrictEqual(S.searchStudents(four, 'баты ахм'), { status: 'too_many', results: [], total: 4 });
  assert.strictEqual(S.MAX_RESULTS, 3);
});

test('search: Latin lookalike letters inside Cyrillic names still match', () => {
  const recs = ['Tөлеуғазы Алдияр Қуандықұлы', 'Iңкар Киясова', 'Tұрсынбек Mади Мұратұлы', 'Agayeva Zakhirat']
    .map(n => ({ n }));
  const first = q => (S.searchStudents(recs, q).results[0] || {}).n;
  assert.strictEqual(first('толеугазы алдияр'), 'Tөлеуғазы Алдияр Қуандықұлы'); // Latin T in the sheet
  assert.strictEqual(first('Төлеуғазы Алд'), 'Tөлеуғазы Алдияр Қуандықұлы');
  assert.strictEqual(first('инкар кияс'), 'Iңкар Киясова');                          // Latin I
  assert.strictEqual(first('мади турсынбек'), 'Tұрсынбек Mади Мұратұлы');     // Latin T and M
  assert.strictEqual(first('agayeva zakh'), 'Agayeva Zakhirat');                     // Latin names untouched
});

test('updated timestamp is read from students.json and formatted like the onboarding app', () => {
  const src = S.parseSource(JSON.stringify({ updated: '2026-10-16T07:24:05+00:00', students: [['Иван Петров', 'Вторник', '10:30-12:30', 'Almas', 'Almas']] }));
  assert.strictEqual(src.records.length, 1);
  assert.strictEqual(src.updated, '2026-10-16T07:24:05+00:00');
  const d = new Date('2026-10-16T07:24:05+00:00');
  const pad = n => String(n).padStart(2, '0');
  assert.strictEqual(S.formatUpdated(src.updated), `${pad(d.getDate())}.${pad(d.getMonth() + 1)}.${d.getFullYear()}, ${pad(d.getHours())}:${pad(d.getMinutes())}`);
  assert.strictEqual(S.formatUpdated('2026-10-14'), '14.10.2026');   // older files stored only the date
  assert.strictEqual(S.formatUpdated(null), '');
  assert.strictEqual(S.formatUpdated('garbage'), '');
  assert.strictEqual(S.parseSource('[["Иван Петров","Вторник","10:30-12:30","",""]]').updated, null);
});

test('room (Кабинет) is read from rows and from the «Зона обучения» CSV column', () => {
  const [rec] = S.fromJson({ students: [['Кумарбеков Диар', 'Понедельник', '10:30-12:30', 'Ayaulym', '', 'Онбординг', 'diar.k@tumo.world', '3 этаж, 7 WR']] });
  assert.strictEqual(rec.room, '3 этаж, 7 WR');
  assert.strictEqual(rec.stage, 'Онбординг');
  const [csvRec] = S.fromCsv('ФИО,День SL,Время,Зона обучения\nКумарбеков Диар,Понедельник,10:30,3 этаж 7 WR\n');
  assert.strictEqual(csvRec.room, '3 этаж 7 WR');
});

test('coachName shows coach names in Cyrillic like tumo-onb-app', () => {
  assert.strictEqual(S.coachName('Dana Akhmetova', 'ru'), 'Дана Ахметова');
  assert.strictEqual(S.coachName('Alinur', 'kk'), 'Әлінұр');
  assert.strictEqual(S.coachName('Alinur', 'ru'), 'Алинур');
  assert.strictEqual(S.coachName('Ayaulym', 'ru'), 'Аяулым');
  assert.strictEqual(S.coachName('Aruzhan Torebek', 'ru'), 'Аружан Торебек');
  assert.strictEqual(S.coachName('Tahmina', 'ru'), 'Тахмина');
  assert.strictEqual(S.coachName('Gulim (+Dana Kurak)', 'kk'), 'Гүлім (+Дана Курак)');
  assert.strictEqual(S.coachName('Назым', 'ru'), 'Назым');
  assert.strictEqual(S.coachName('', 'ru'), '');
});

test('status (inactive / waitlist) is read from the 9th column', () => {
  const recs = S.fromJson({ students: [
    ['Шаймерденова Айша Азаматовна', '', '', '', '', 'Самообучение', '', '', 'inactive'],
    ['Дорт Эсманур', '', '', '', '', 'Самообучение', '', '', 'waitlist'],
    ['Аскерұлы Есбер', 'Понедельник', '10:30-12:30', 'Gulnaz', 'Gulnaz', 'Самообучение', 'a@tumo.world']] });
  assert.deepStrictEqual(recs.map(r => r.status), ['inactive', 'waitlist', '']);
  assert.strictEqual(S.searchStudents(recs, 'шаймерденова айша').results[0].status, 'inactive');
});

test('studentId is stable across spelling variants and differs between students', () => {
  assert.strictEqual(S.studentId('Аскерұлы Есбер'), S.studentId('  АСКЕРУЛЫ   есбер '));
  assert.notStrictEqual(S.studentId('Аскерұлы Есбер'), S.studentId('Аскерұлы Ерлан'));
  assert.match(S.studentId('Аскерұлы Есбер'), /^[0-9a-z]{7}$/);
  const raw = JSON.parse(fs.readFileSync(path.join(__dirname, '..', 'data', 'students.json'), 'utf8')).students;
  const ids = new Set(raw.map(r => S.studentId(r[0])));
  const names = new Set(raw.map(r => r[0]));
  assert.strictEqual(ids.size, names.size, 'no id collisions in the real data');
});

test('parseScheduleText reads RU/KZ day names, abbreviations and times', () => {
  assert.deepStrictEqual(S.parseScheduleText('Вторник, Пятница : 16:30–18:30'), { days: ['TU', 'FR'], start: '16:30', end: '18:30' });
  assert.deepStrictEqual(S.parseScheduleText('Вт/Пт 16:30-18:30'), { days: ['TU', 'FR'], start: '16:30', end: '18:30' });
  assert.deepStrictEqual(S.parseScheduleText('ср 15.00'), { days: ['WE'], start: '15:00', end: '17:00' });
  assert.deepStrictEqual(S.parseScheduleText('Дүйсенбі, Бейсенбі 10:30'), { days: ['MO', 'TH'], start: '10:30', end: '12:30' });
  assert.strictEqual(S.parseScheduleText('скоро'), null);
});

const WS = (title, time, start, end, changed) => [title, '3 этаж, 5 WR', 'Akhmet', time, start, end, changed || ''];

test('buildIcs: weekly class (SL main day / onboarding both days) and current + next workshops with their dates', () => {
  const [sl, onb, inactive] = S.fromJson({ students: [
    ['Аскерұлы Есбер', 'Понедельник', '10:30-12:30', 'Gulnaz', 'Gulnaz', 'Самообучение', '', '', '',
      [WS('Robotics, 1', 'Ср 15:00-17:00', '2026-10-01', '2026-10-31'), WS('Game Dev 2', 'Вт, Пт 16:30–18:30', '2026-11-03', '2026-11-27')]],
    ['Кумарбеков Диар', 'Понедельник', '10:30-12:30', 'Ayaulym', '', 'Онбординг', 'd@tumo.world', '3 этаж, 7 WR', ''],
    ['Шаймерденова Айша', '', '', '', '', 'Самообучение', '', '', 'inactive']] });
  const opts = { now: new Date(2026, 9, 27, 9), location: 'TUMO Astana', classTitle: 'TUMO: самообучение', workshopTitle: 'TUMO: воркшоп' };
  const ics = S.buildIcs(sl, opts);
  assert.match(ics, /^BEGIN:VCALENDAR\r\n/);
  assert.match(ics, /DTSTART;TZID=Asia\/Almaty:20261102T103000\r\n/);       // class: next Monday
  assert.match(ics, /RRULE:FREQ=WEEKLY;BYDAY=MO\r\n/);
  assert.match(ics, /SUMMARY:TUMO: воркшоп: Robotics\\, 1\r\n/);           // current, comma escaped
  assert.match(ics, /RRULE:FREQ=WEEKLY;BYDAY=WE;UNTIL=20261031T185959Z\r\n/);
  assert.match(ics, /DTSTART;TZID=Asia\/Almaty:20261103T163000\r\n/);       // next: from its start date
  assert.match(ics, /RRULE:FREQ=WEEKLY;BYDAY=TU,FR;UNTIL=20261127T185959Z\r\n/);
  assert.match(ics, /TRIGGER:-PT1H/);
  for (const line of ics.split('\r\n')) assert.ok(Buffer.byteLength(line) <= 75, line);
  assert.match(S.buildIcs(onb, opts), /RRULE:FREQ=WEEKLY;BYDAY=MO,TH\r\n/);
  assert.strictEqual(S.buildIcs(inactive, opts), '');
  // Google links: a workshop until its end; the class from after the running workshop
  let g = new URL(S.workshopCalendarUrl(sl, sl.workshops[0], opts));
  assert.strictEqual(g.searchParams.get('text'), 'TUMO: воркшоп: Robotics, 1');
  assert.strictEqual(g.searchParams.get('recur'), 'RRULE:FREQ=WEEKLY;BYDAY=WE;UNTIL=20261031T185959Z');
  assert.strictEqual(g.searchParams.get('ctz'), 'Asia/Almaty');
  g = new URL(S.googleCalendarUrl(onb, opts));
  assert.strictEqual(g.searchParams.get('text'), 'TUMO: самообучение');
  assert.strictEqual(g.searchParams.get('recur'), 'RRULE:FREQ=WEEKLY;BYDAY=MO,TH');
  assert.strictEqual(g.searchParams.get('dates'), '20261029T103000/20261029T123000');   // next Thursday
  assert.strictEqual(S.googleCalendarUrl(inactive, opts), '');
});

test('workshopTimeline: current / next workshop and the alerts', () => {
  const rec = ws => S.fromJson({ students: [['Иван Петров', 'Вторник', '10:30-12:30', 'Almas', '', 'Самообучение', '', '', '', ws]] })[0];
  const now = new Date(2026, 9, 30, 12);
  let tl = S.workshopTimeline(rec([WS('Old', '', '2026-09-01', '2026-09-30'), WS('Robotics', '', '2026-10-01', '2026-10-31'),
                                   WS('Game Dev', '', '2026-11-03', '2026-11-27', '2026-10-29'), WS('Later', '', '2026-12-01', '')]), now);
  assert.strictEqual(tl.current.title, 'Robotics');      // finished «Old» is dropped
  assert.strictEqual(tl.previous.title, 'Old');         // …and shown as «Прошедший воркшоп»
  assert.strictEqual(tl.next.title, 'Game Dev');         // the earliest not yet started
  assert.strictEqual(tl.nextSoon, true);                 // starts in 4 days
  assert.strictEqual(tl.changed, true);                  // changed yesterday
  tl = S.workshopTimeline(rec([WS('Robotics', '', '2026-10-01', '2026-10-31', '2026-09-01'), WS('Far', '', '2026-12-20', '')]), now);
  assert.deepStrictEqual([tl.next.title, tl.nextSoon, tl.changed], ['Far', false, false]);
  tl = S.workshopTimeline(rec([WS('No dates', 'Пн 15:00', '', '')]), now);
  assert.deepStrictEqual([tl.current.title, tl.next], ['No dates', null]);   // undated = current
  tl = S.workshopTimeline(rec([]), now);
  assert.deepStrictEqual([tl.current, tl.next, tl.nextSoon, tl.changed], [null, null, false, false]);
  // December over, January not started yet: previous = December, next = January
  tl = S.workshopTimeline(rec([WS('Robotics I', '', '2026-11-23', '2026-12-20'), WS('3D Modeling II', '', '2027-01-11', '2027-02-07')]),
                          new Date(2026, 11, 25, 12));
  assert.deepStrictEqual([tl.previous.title, tl.current, tl.next.title], ['Robotics I', null, '3D Modeling II']);
  // the last session's day already counts as past: Вт/Пт 24.11–20.12 ends with Пт 18.12
  tl = S.workshopTimeline(rec([WS('3D Modeling II', 'Вт, Пт 16:30–18:30', '2026-11-24', '2026-12-20')]), new Date(2026, 11, 18, 9));
  assert.deepStrictEqual([tl.previous && tl.previous.title, tl.current], ['3D Modeling II', null]);
  tl = S.workshopTimeline(rec([WS('3D Modeling II', 'Вт, Пт 16:30–18:30', '2026-11-24', '2026-12-20')]), new Date(2026, 11, 17, 9));
  assert.deepStrictEqual([tl.previous, tl.current.title], [null, '3D Modeling II']);
});

test('workshop dates: one month, clipped to the days the group meets', () => {
  const w = (start, end, time) => S.fromJson({ students: [['Иван Петров', 'Вторник', '10:30-12:30', 'Almas', '', 'Самообучение', '', '', '',
    [['3D-моделирование I', '3 этаж, WR 5', 'Rizakhmet', time, start, end, '']]]] })[0].workshops[0];
  const ws = w('2026-10-26', '2026-11-22', 'Пн, Чт 10:30–12:30');
  assert.strictEqual(ws.leader, 'Rizakhmet');
  assert.strictEqual(S.formatDateRange(S.workshopDates(ws), 'ru'), '26 октября – 19 ноября');   // last Thursday
  assert.strictEqual(S.formatDateRange(S.workshopDates(ws), 'kk'), '26 қазан – 19 қараша');
  // no end date in the sheet: a month from the start (25.11), last meeting Monday 23.11
  assert.strictEqual(S.formatDateRange(S.workshopDates(w('2026-10-26', '', 'Пн, Чт 10:30')), 'ru'), '26 октября – 23 ноября');
  assert.strictEqual(S.workshopEnd(w('2026-10-26', '', '')).getDate(), 25);
  assert.strictEqual(S.formatDateRange(S.workshopDates(w('2026-12-14', '2027-01-10', '')), 'ru'), '14 декабря 2026 – 10 января 2027');
  assert.strictEqual(S.workshopDates(w('', '2026-11-22', 'Пн 10:30')), null);
});

test('during a workshop: stage «Воркшоп», class calendar resumes after it', () => {
  const [r] = S.fromJson({ students: [['Иван Петров', 'Вторник', '10:30-12:30', 'Almas', '', 'Самообучение', '', '', '',
    [['3D-моделирование I', '3 этаж, WR 5', 'Rizakhmet', 'Пн, Чт 10:30–12:30', '2026-10-26', '2026-11-22', '']]]] });
  const during = new Date(2026, 9, 30, 12), before = new Date(2026, 9, 20), after = new Date(2026, 10, 23);
  assert.strictEqual(S.effectiveStage(r, during), S.WORKSHOP_STAGE);
  assert.strictEqual(S.effectiveStage(r, before), 'Самообучение');
  assert.strictEqual(S.effectiveStage(r, after), 'Самообучение');
  assert.strictEqual(S.formatDay(S.classResumes(r, during), 'ru'), '23 ноября');
  const opts = { now: during, location: 'TUMO Astana', classTitle: 'TUMO: самообучение', workshopTitle: 'TUMO: воркшоп' };
  assert.match(S.buildIcs(r, opts), /DTSTART;TZID=Asia\/Almaty:20261124T103000\r\n/);   // first Tuesday after 22.11
  assert.match(S.buildIcs(r, opts), /BYDAY=MO,TH;UNTIL=20261122T185959Z/);
  const g = new URL(S.workshopCalendarUrl(r, r.workshops[0], opts)).searchParams;
  assert.strictEqual(g.get('dates'), '20261102T103000/20261102T123000');                 // next workshop session
  assert.strictEqual(g.get('recur'), 'RRULE:FREQ=WEEKLY;BYDAY=MO,TH;UNTIL=20261122T185959Z');
  assert.strictEqual(g.get('location'), '3 этаж, WR 5, TUMO Astana');
  // the class: from the first Tuesday after the workshop, during it and after it
  assert.strictEqual(new URL(S.googleCalendarUrl(r, opts)).searchParams.get('dates'), '20261124T103000/20261124T123000');
  assert.strictEqual(new URL(S.googleCalendarUrl(r, { ...opts, now: after })).searchParams.get('dates'), '20261124T103000/20261124T123000');
  assert.strictEqual(S.workshopCalendarUrl(r, { ...r.workshops[0], time: 'скоро' }, opts), '');
  assert.strictEqual(S.formatDay(new Date(2026, 10, 23), 'kk-loc'), '23 қарашада');
});

test('workshopLeaderEmail: the sheet\'s leader name (Latin / Cyrillic, surname or first name) -> email', () => {
  assert.strictEqual(S.workshopLeaderEmail('Rizakhmet'), 'rizahmet.dauletbay@tumo.center');
  assert.strictEqual(S.workshopLeaderEmail('Мырзахмет Аружан'), 'aruzhan.myrzakhmet@tumo.center');
  assert.strictEqual(S.workshopLeaderEmail('Жүнісбек Марғұлан Серікқалиұлы'), 'margulan.zhunisbek@tumo.center');
  assert.strictEqual(S.workshopLeaderEmail('Dana Akhmetova'), 'akhmetova.dana@tumo.center');
  assert.strictEqual(S.workshopLeaderEmail('Ертаев'), 'ramazan.yertayev@tumo.center');
  assert.strictEqual(S.workshopLeaderEmail('Иван Петров'), '');
  assert.strictEqual(S.workshopLeaderEmail(''), '');
});

test('upcoming workshop: the prerequisite activities and their status', () => {
  const [r] = S.fromJson({ students: [['Иван Петров', 'Вторник', '10:30-12:30', 'Almas', '', 'Самообучение', '', '', '',
    [['Робототехника I', '2 этаж, WR 1', 'Бердиходжаев Адилбек', 'Пн, Чт 10:30–12:30', '2026-11-23', '2026-12-20', '',
      [['Falling Bananas: The Beginning', 'Awarded'], ['Falling Bananas: The End', 'Not Opened'], ['', 'Working']]]]]] });
  const w = r.workshops[0];
  assert.deepStrictEqual(w.activities, [{ name: 'Falling Bananas: The Beginning', status: 'awarded' },
                                        { name: 'Falling Bananas: The End', status: 'not opened' }]);
  const tl = S.workshopTimeline(r, new Date(2026, 10, 2));
  assert.deepStrictEqual([tl.current, tl.next.title], [null, 'Робототехника I']);
  assert.strictEqual(S.formatDateRange(S.workshopDates(w), 'ru'), '23 ноября – 17 декабря');
  assert.deepStrictEqual(S.fromJson({ students: [['A B', '', '', '', '', '', '', '', '', [['X', '', '', '', '', '', '']]]] })[0].workshops[0].activities, []);
});

test('fromJson keeps the stream of «6 ПОТОК» rows (field 11)', () => {
  const [six, old] = S.fromJson({ students: [
    ['Иван Петров', 'Понедельник', '10:30-12:30', 'Danel', '', 'Онбординг', '', '2 этаж, зона SL', '', [], '6'],
    ['Анна Смирнова', 'Вторник', '14:30-16:30', 'Alen', '', 'Онбординг', '', '', '', []],
  ] });
  assert.equal(six.stream, '6');
  assert.equal(old.stream, '');
});
