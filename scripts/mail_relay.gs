// Google Apps Script mail relay for Anchorline Capital (the host blocks SMTP; this sends over HTTPS).
// Lives on the system's Gmail account. Deploy > New deployment > Web app, Execute as: Me, Access: Anyone.
// Recipients are fixed inside the script: To must be squad_1, and the Bcc must be the operator's address,
// so the endpoint cannot be used to mail anyone else. Set TO and BCC below in the deployed copy.
var TO = 'squad_1@pg27.mesaschool.co';
var BCC = 'operator address here';
function doPost(e) {
  var b = JSON.parse(e.postData.contents);
  var out = function (o) { return ContentService.createTextOutput(JSON.stringify(o)).setMimeType(ContentService.MimeType.JSON); };
  if (String(b.to).toLowerCase() !== TO) return out({ ok: false, error: 'recipient not allowed' });
  var opts = { name: 'Anchorline Capital', bcc: BCC };
  if (b.html) opts.htmlBody = b.html;
  GmailApp.sendEmail(TO, b.subject, b.text, opts);
  return out({ ok: true });
}
