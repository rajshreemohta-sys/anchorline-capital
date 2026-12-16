// Google Apps Script mail relay for Anchorline Capital.
// Deploy from the system's Gmail account: Deploy > New deployment > Web app, Execute as: Me, Access: Anyone.
// Set Script Properties RELAY_SECRET (same as MAIL_RELAY_SECRET on Render) and ALLOWED_TO (squad_1 address).
function doPost(e) {
  var p = PropertiesService.getScriptProperties();
  var body = JSON.parse(e.postData.contents);
  var out = function (o) { return ContentService.createTextOutput(JSON.stringify(o)).setMimeType(ContentService.MimeType.JSON); };
  if (!body.secret || body.secret !== p.getProperty('RELAY_SECRET')) return out({ ok: false, error: 'bad secret' });
  if (String(body.to).toLowerCase() !== String(p.getProperty('ALLOWED_TO')).toLowerCase()) return out({ ok: false, error: 'recipient not allowed' });
  var opts = { name: 'Anchorline Capital' };
  if (body.bcc) opts.bcc = body.bcc;
  if (body.html) opts.htmlBody = body.html;
  GmailApp.sendEmail(body.to, body.subject, body.text, opts);
  return out({ ok: true });
}
