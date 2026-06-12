/**
 * Runs on edit, triggered by checkboxes in Column A.
 * Reads the server URL from cell A1 before sending the active row's data.
 */
function onEditTrigger(e) {
  const sheetName = "Master"; // ⚠️ Change to your sheet name
  const triggerColumn = 3; // Column A
  const urlCell = "A2"; // Cell where you'll paste the ngrok URL

  const range = e.range;
  const sheet = range.getSheet();

  if (
    sheet.getName() !== sheetName ||
    range.getColumn() !== triggerColumn ||
    e.value !== "TRUE"
  ) {
    return;
  }

  const ui = SpreadsheetApp.getUi();
  const activeRow = range.getRow();

  if (activeRow < 2) {
    return;
  }

  const serverUrl = sheet.getRange(urlCell).getValue();
  if (!serverUrl) {
    // FIX: Added ui.ButtonSet.OK
    ui.alert(
      "Configuration Error",
      "Please paste the ngrok URL into cell A1.",
      ui.ButtonSet.OK,
    );
    return;
  }

  const headers = sheet.getRange("E1:AD1").getValues()[0];
  const rowData = sheet.getRange(activeRow, 5, 1, 26).getValues()[0];

  const submission = {};
  headers.forEach((header, index) => {
    const value = rowData[index];

    // IMPROVEMENT: Only add data to the object if both the header and the cell value are not blank
    if (header && value) {
      const cleanHeader = header.replace(/[^a-zA-Z0-9]/g, "");
      submission[cleanHeader] = String(value);
    }
  });

  const url = `${serverUrl}/submit`;
  const options = {
    method: "post",
    contentType: "application/json",
    payload: JSON.stringify(submission),
  };

  try {
    UrlFetchApp.fetch(url, options);
    // FIX: Added ui.ButtonSet.OK
  } catch (err) {
    // FIX: Added ui.ButtonSet.OK
    ui.alert(
      "Connection Error",
      `Could not connect to the server at ${serverUrl}. Is it running correctly?`,
      ui.ButtonSet.OK,
    );
    range.setValue(false);
  }
}

// function onFormSubmit(e) {
//   // CONFIGURATION: Change these two sheet names to match yours.
//   const targetSheetName = "Master";
//   const columnShift = 4;
//   const checkboxColumn = 3;

//   // Do not edit below this line
//   const ss = SpreadsheetApp.getActiveSpreadsheet();
//   const targetSheet = ss.getSheetByName(targetSheetName);

//   // Get form data and prepare the shifted row
//   const newRowValues = e.range.getValues()[0];
//   const emptyCells = Array(columnShift).fill("");
//   const shiftedRow = emptyCells.concat(newRowValues);

//   // Find the next empty row and define the range to paste into
//   const nextRow = targetSheet.getLastRow() + 1;
//   const targetRange = targetSheet.getRange(nextRow, 1, 1, shiftedRow.length);

//   // Paste the shifted data
//   targetRange.setValues([shiftedRow]);

//   // Create the checkbox rule
//   const checkboxRule = SpreadsheetApp.newDataValidation().requireCheckbox().build();

//   // Get the specific cell (e.g., C in the new row) and apply the rule
//   targetSheet.getRange(nextRow, checkboxColumn).setDataValidation(checkboxRule);
// }

function onFormSubmit(e) {
  // CONFIGURATION: Change these two sheet names to match yours.
  const targetSheetName = "Master";
  const columnShift = 4;
  const checkboxColumn = 3;

  // Do not edit below this line
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const targetSheet = ss.getSheetByName(targetSheetName);

  // Get form data and prepare the shifted row
  const newRowValues = e.range.getValues()[0];
  const emptyCells = Array(columnShift).fill("");
  let shiftedRow = emptyCells.concat(newRowValues); // Use 'let' to allow modification

  // --- START: Data Cleaning Section ---
  // Note: Array indices are zero-based, so Column A is 0, B is 1, etc.

  // Column G (index 6): Remove all whitespace
  if (typeof shiftedRow[6] === "string") {
    shiftedRow[6] = shiftedRow[6].replace(/\s/g, "");
  }

  // Column M (index 12): Remove all dashes
  if (typeof shiftedRow[12] === "string") {
    shiftedRow[12] = shiftedRow[12].replace(/-/g, "");
  }

  // Columns to remove '£' from
  const currencyColumns = [13, 14, 17, 20, 23, 26]; // N, O, R, U, X, AA
  currencyColumns.forEach((colIndex) => {
    if (typeof shiftedRow[colIndex] === "string") {
      shiftedRow[colIndex] = shiftedRow[colIndex].replace(/£/g, "");
    }
  });
  // --- END: Data Cleaning Section ---

  // Find the next empty row and define the range to paste into
  const nextRow = targetSheet.getLastRow() + 1;
  const targetRange = targetSheet.getRange(nextRow, 1, 1, shiftedRow.length);

  // Paste the clean, shifted data
  targetRange.setValues([shiftedRow]);

  // Create the checkbox rule
  const checkboxRule = SpreadsheetApp.newDataValidation()
    .requireCheckbox()
    .build();

  // Get the specific cell (e.g., C in the new row) and apply the rule
  targetSheet.getRange(nextRow, checkboxColumn).setDataValidation(checkboxRule);
}
