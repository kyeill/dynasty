/**
 * dynasty -> Google Sheets
 *
 * Pulls every board and roster from the GitHub repo into tabs of the
 * spreadsheet this script is attached to. GitHub Actions refreshes them each
 * morning, so this depends on no local machine.
 *
 * The repo is private, so this needs a read-only GitHub key for that one repo
 * in the script property GITHUB_KEY (Project Settings -> Script Properties).
 * Without one it reads the public address, which works only for a public repo.
 *
 * ONE SHEET, SIX TABS -- it does all three sports in one pass:
 *
 *     NBA Rankings   NBA Rosters
 *     NFL Rankings   NFL Rosters
 *     MLB Rankings   MLB Rosters
 *
 * It only ever touches tabs with those exact names, so it is safe to attach to
 * the same spreadsheet that holds your roster input tabs (MLB / NFL / NBA /
 * Mapping) -- those names do not collide and will not be overwritten.
 *
 * SETUP (once):
 *   1. Extensions -> Apps Script.
 *   2. Delete the placeholder code, paste this file, Save.
 *   3. Run `importAll` once and approve the authorization prompt.
 *      (Google warns the app is "unverified" because you wrote it.
 *       Advanced -> Go to <project> is the way through.)
 *   4. Run `createDailyTrigger` once to schedule it (10am and 7pm -- see
 *      the note there; it deletes its own duplicates, so re-run freely).
 */

var RAW = 'https://raw.githubusercontent.com/kyeill/dynasty-ranks/main/output/';
var API = 'https://api.github.com/repos/kyeill/dynasty-ranks/contents/output/';
var SPORTS = ['NBA', 'NFL', 'MLB'];

// prefix in the repo -> suffix of the tab name here
var IMPORTS = [
  { prefix: 'combined_rankings_', suffix: 'Rankings' },
  { prefix: 'rosters_',           suffix: 'Rosters'  }
];


/** One file from output/: with the key through GitHub's API, else the public address. */
function fetchFile_(file) {
  var key = PropertiesService.getScriptProperties().getProperty('GITHUB_KEY');
  if (key) {
    return UrlFetchApp.fetch(API + file + '?ref=main', {
      muteHttpExceptions: true,
      headers: {
        Authorization: 'Bearer ' + key.trim(),
        Accept: 'application/vnd.github.raw+json'
      }
    });
  }
  // cache-bust: raw.githubusercontent caches hard, and a stale copy would
  // look exactly like "the refresh didn't run".
  return UrlFetchApp.fetch(RAW + file + '?t=' + Date.now(),
                           { muteHttpExceptions: true });
}


function importAll() {
  var book = SpreadsheetApp.getActiveSpreadsheet();
  var done = [], missed = [];

  SPORTS.forEach(function (sport) {
    IMPORTS.forEach(function (spec) {
      var file = spec.prefix + sport.toLowerCase() + '.csv';
      var resp = fetchFile_(file);
      if (resp.getResponseCode() !== 200) {
        missed.push(file + ' (HTTP ' + resp.getResponseCode() + ')');
        return;
      }
      var values = parseCsv_(resp.getContentText());
      if (!values.length) {
        missed.push(file + ' (empty)');
        return;
      }
      writeTab_(book, sport + ' ' + spec.suffix, values);
      done.push(sport + ' ' + spec.suffix + ': ' + (values.length - 1));
    });
  });

  importStatus_(book);

  if (missed.length) {
    Logger.log('could not import: %s', missed.join(', '));
  }
  if (!done.length) {
    throw new Error('Nothing imported. Check ' + RAW + ' is reachable.');
  }
  book.toast(done.join('  |  '), 'dynasty imported', 6);
  Logger.log('imported: %s', done.join(', '));
}


/** Kept so triggers created against the old name still work. */
function importRankings() {
  importAll();
}


/**
 * All three sports' source status, merged into one tab.
 *
 * This is the tab to look at when a board seems wrong. A source that has gone
 * dark falls back to its last good copy rather than failing, which keeps the
 * board alive -- but means a stale column looks exactly like a fresh one. Here
 * it says so: `stale = YES` with how many days old the data is.
 */
function importStatus_(book) {
  var rows = [refreshLine_(), ['', '', '', '', '', ''],
              ['sport', 'source', 'rows', 'stale', 'age_days', 'note']];
  SPORTS.forEach(function (sport) {
    var resp = fetchFile_('_source_status_' + sport.toLowerCase() + '.csv');
    if (resp.getResponseCode() !== 200) return;
    var parsed = parseCsv_(resp.getContentText());
    parsed.slice(1).forEach(function (r) {
      rows.push([sport].concat(r));
    });
  });
  if (rows.length > 3) {
    writeTab_(book, 'Source Status', rows);
  }
}


/**
 * The single most important line in the sheet: when the data was last rebuilt.
 *
 * Without it a dead pipeline is invisible. This script would keep succeeding,
 * keep writing the same numbers, and the tabs would look completely normal
 * however long the refresh had been stopped -- which is exactly what happened
 * while the GitHub schedule was silently never firing. Everything else here
 * reports on a run that HAPPENED; this reports whether one happened at all.
 */
function refreshLine_() {
  var resp = fetchFile_('_last_refresh.txt');
  if (resp.getResponseCode() !== 200) {
    return ['LAST REFRESHED', 'unknown', 'could not read _last_refresh.txt',
            '', '', ''];
  }
  var stamp = resp.getContentText().trim();
  var days = Math.floor(
      (new Date().setHours(0, 0, 0, 0) - new Date(stamp + 'T00:00:00')) / 86400000);
  var age = isNaN(days) ? '' :
            days <= 0 ? 'today' :
            days === 1 ? 'yesterday' : days + ' days ago';
  // Two days means a refresh was missed entirely -- it runs daily.
  var flag = (!isNaN(days) && days >= 2) ? 'STALE -- the daily refresh has not run' : '';
  return ['LAST REFRESHED', stamp, age, flag, '', ''];
}


/** CSV text -> rows, with the BOM stripped and numerics restored. */
function parseCsv_(text) {
  // The CSVs carry a BOM so Excel reads accents correctly. Left in place it
  // would turn the first header into "﻿combined_rank".
  if (text.charCodeAt(0) === 0xFEFF) {
    text = text.slice(1);
  }

  var rows = Utilities.parseCsv(text);
  if (!rows.length) return [];

  // parseCsv gives strings, so ranks would sort as 1, 10, 100, 2. Convert
  // anything fully numeric back to a number; leave names and teams alone.
  var body = rows.slice(1).map(function (row) {
    return row.map(function (cell) {
      if (cell === '') return '';
      return /^-?\d+(\.\d+)?$/.test(cell) ? Number(cell) : cell;
    });
  });
  return [rows[0]].concat(body);
}


/** Overwrite one tab, creating it if needed. */
function writeTab_(book, title, values) {
  var tab = book.getSheetByName(title) || book.insertSheet(title);
  tab.clearContents();
  tab.getRange(1, 1, values.length, values[0].length).setValues(values);
  tab.setFrozenRows(1);
  tab.getRange(1, 1, 1, values[0].length).setFontWeight('bold');
  tab.autoResizeColumns(1, Math.min(values[0].length, 12));
}


/** Schedule a daily refresh. Safe to re-run -- it clears its own duplicates. */
function createDailyTrigger() {
  ScriptApp.getProjectTriggers().forEach(function (t) {
    var fn = t.getHandlerFunction();
    if (fn === 'importAll' || fn === 'importRankings') {
      ScriptApp.deleteTrigger(t);
    }
  });
  // TWO imports: 10am and 7pm.
  //
  // The evening one came first, when GitHub was delivering this account's
  // scheduled runs so late that the build landed in the early afternoon. A 9am
  // import then ran BEFORE the day's build existed and copied yesterday's
  // files -- successfully, every day, for weeks, with no error anywhere.
  //
  // Since the early crons were added the build lands around 7:20am, so a lone
  // 7pm import means a morning build sits unseen for eleven hours. That is the
  // whole reason Kyle could not see a Wednesday roster paste on Thursday
  // morning: the build HAD picked it up at 7:33am; the sheet simply had not
  // looked yet.
  //
  // 10am catches the normal morning build. 7pm stays as the backstop for the
  // days GitHub delivers late, so neither failure mode can strand a day's data.
  ScriptApp.newTrigger('importAll').timeBased().atHour(10).everyDays(1).create();
  ScriptApp.newTrigger('importAll').timeBased().atHour(19).everyDays(1).create();
  Logger.log('Daily triggers created for 10am and 7pm.');
}
