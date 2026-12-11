/**
 * PrintGuard Pro -- Bridge leger sans risque pour Adobe Acrobat Pro (macOS 26.1+)
 * Emplacement : ~/Library/Application Support/Adobe/Acrobat/DC/JavaScripts/PrintGuardPro.js
 *
 * Aucun fichier d'Adobe Acrobat.app n'est modifie.
 * Pour desinstaller : supprimez simplement ce fichier ou lancez uninstall.command.
 */

var PRINTGUARD_BASE_URL = "http://127.0.0.1:47821";

function _printGuardResolveDoc(doc) {
    if (doc) return doc;
    if (app.activeDocs && app.activeDocs.length > 0) return app.activeDocs[0];
    return null;
}

function _printGuardSafeFileName(doc) {
    var raw = (doc && doc.documentFileName) ? doc.documentFileName : "document.pdf";
    var safe = raw.replace(/[^A-Za-z0-9._-]/g, "_");
    if (!/\.pdf$/i.test(safe)) {
        safe += ".pdf";
    }
    return safe;
}

function _printGuardShowBoxesLocal(activeDoc) {
    var p = activeDoc.pageNum || 0;
    var ptToMm = 25.4 / 72.0;
    var fmtBox = function (boxName) {
        var r = activeDoc.getPageBox(boxName, p);
        if (!r) return boxName + " : non d\u00e9finie";
        var w = (Math.abs(r[2] - r[0]) * ptToMm).toFixed(2);
        var h = (Math.abs(r[1] - r[3]) * ptToMm).toFixed(2);
        return boxName + " : " + w + " \u00d7 " + h + " mm";
    };
    var msg =
        "Page " + (p + 1) + " / " + activeDoc.numPages + " \u2014 Bo\u00eetes PDF :\n\n" +
        fmtBox("Media") + "\n" +
        fmtBox("Crop") + "\n" +
        fmtBox("Trim") + "\n" +
        fmtBox("Bleed") + "\n" +
        fmtBox("Art");
    app.alert(msg, 3, 0, "PrintGuard Pro \u2014 Inspecteur Bo\u00eetes (mm)");
}

var fPrintGuard_PromptPinAndRetry = app.trustedFunction(function (activeDoc, actionName, profileId) {
    app.beginPriv();
    try {
        var pin = app.response({
            cQuestion: "Premi\u00e8re utilisation sur ce Mac : saisissez le code PIN PrintGuard Pro pour l'activer :",
            cTitle: "PrintGuard Pro \u2014 Activation",
            bPassword: true
        });
        if (!pin) {
            app.endPriv();
            return;
        }

        var reqStream = util.streamFromString(JSON.stringify({ pin: pin }), "utf-8");
        Net.HTTP.request({
            cVerb: "POST",
            cURL: PRINTGUARD_BASE_URL + "/api/auth/unlock",
            aHeaders: [
                { name: "Content-Type", value: "application/json" },
                { name: "Accept", value: "application/json" }
            ],
            oRequest: reqStream,
            oHandler: {
                response: function (msg, uri, err) {
                    if (err != undefined) {
                        app.alert("Impossible de contacter le moteur PrintGuard Pro.", 0, 0, "PrintGuard Pro");
                        return;
                    }
                    try {
                        var res = JSON.parse(util.stringFromStream(msg, "utf-8"));
                        if (!res.ok) {
                            app.alert(res.error || "Code PIN incorrect.", 0, 0, "PrintGuard Pro \u2014 Activation");
                            return;
                        }
                        if (actionName === "show_boxes") {
                            _printGuardShowBoxesLocal(activeDoc);
                        } else {
                            fPrintGuard_CallEngine(activeDoc, actionName, profileId);
                        }
                    } catch (e) {
                        app.alert("Erreur lors de l'activation : " + e, 0, 0, "PrintGuard Pro");
                    }
                }
            }
        });
    } catch (e) {
        app.alert("Erreur PrintGuard Pro : " + e, 0, 0, "PrintGuard Pro");
    }
    app.endPriv();
});

function _printGuardHandleSyncResponse(msg, err, activeDoc, actionName, profileId) {
    if (err != undefined) {
        var answer = app.alert(
            "Le moteur local PrintGuard Pro (127.0.0.1:47821) ne r\u00e9pond pas encore.\n\n" +
            "Lancez 'start_studio.command' (ou installez le service via 'install.command').\n\n" +
            "Voulez-vous ouvrir la page du Studio maintenant ?",
            2,
            2,
            "PrintGuard Pro \u2014 Moteur hors ligne"
        );
        if (answer === 4) {
            app.launchURL(PRINTGUARD_BASE_URL, true);
        }
        return;
    }

    try {
        var raw = util.stringFromStream(msg, "utf-8");
        var data = JSON.parse(raw);

        if (data.locked === true) {
            if (data.pin_configured === false) {
                app.alert(
                    "Aucun code PIN n'est encore d\u00e9fini.\n\n" +
                    "Double-cliquez sur 'set_pin.command' dans le dossier du projet pour d\u00e9finir votre PIN d'activation.",
                    1,
                    0,
                    "PrintGuard Pro \u2014 PIN requis"
                );
                return;
            }
            fPrintGuard_PromptPinAndRetry(activeDoc, actionName, profileId);
            return;
        }

        if (data.needs_copy === true) {
            app.alert(
                "macOS bloque l'acc\u00e8s direct du service local \u00e0 ce dossier prot\u00e9g\u00e9 et la lecture directe par Acrobat a \u00e9chou\u00e9.\n\n" +
                "Importez le PDF directement dans le Studio (glisser-d\u00e9poser) sur " + PRINTGUARD_BASE_URL + ".",
                1,
                0,
                "PrintGuard Pro"
            );
            return;
        }

        if (data.error) {
            app.alert("PrintGuard Pro : " + data.error, 0, 0, "PrintGuard Pro");
            return;
        }

        if (actionName === "open_studio") {
            return;
        }

        if (actionName === "annotate") {
            app.alert(
                "Contr\u00f4le termin\u00e9 (" + data.status + ") :\n" +
                "\u2022 Erreurs critiques : " + data.errors + "\n" +
                "\u2022 Avertissements : " + data.warnings + "\n\n" +
                "Le PDF annot\u00e9 va s'ouvrir dans Acrobat :\n" + data.annotated_path,
                3,
                0,
                "PrintGuard Pro \u2014 Rapport annot\u00e9"
            );
        } else if (actionName === "fix_offset" || actionName === "fix_fogra51" || actionName === "fix_fogra52") {
            var label = actionName === "fix_fogra51"
                ? "Pr\u00e9paration Papier Couch\u00e9 (FOGRA51) termin\u00e9e !"
                : (actionName === "fix_fogra52"
                    ? "Pr\u00e9paration Papier Offset (FOGRA52) termin\u00e9e !"
                    : "Correction Offset termin\u00e9e !");
            app.alert(
                label + "\n" +
                "Nouveau fichier g\u00e9n\u00e9r\u00e9 (original pr\u00e9serv\u00e9) :\n" + data.fixed_path,
                3,
                0,
                "PrintGuard Pro \u2014 Action List"
            );
        }
    } catch (parseErr) {
        app.alert("R\u00e9ponse inattendue du moteur PrintGuard Pro : " + parseErr, 0, 0, "PrintGuard Pro");
    }
}

var fPrintGuard_CallEngine = app.trustedFunction(function (doc, actionName, profileId) {
    app.beginPriv();
    try {
        var activeDoc = _printGuardResolveDoc(doc);
        if (!activeDoc || !activeDoc.path) {
            app.alert(
                "Veuillez d'abord enregistrer le fichier PDF sur votre disque avant de lancer PrintGuard Pro.",
                1,
                0,
                "PrintGuard Pro"
            );
            app.endPriv();
            return;
        }

        if (activeDoc.dirty) {
            var proceed = app.alert(
                "Ce document contient des modifications non enregistr\u00e9es dans Acrobat.\n\n" +
                "L'analyse portera sur la derni\u00e8re version enregistr\u00e9e sur disque.\nContinuer ?",
                2,
                2,
                "PrintGuard Pro"
            );
            if (proceed !== 4) {
                app.endPriv();
                return;
            }
        }

        var prof = profileId || "offset_cmyk_300";
        var curPage = (activeDoc.pageNum || 0) + 1;
        var fileStream = null;
        try {
            fileStream = util.readFileIntoStream(activeDoc.path);
        } catch (_streamErr) {
            fileStream = null;
        }

        if (fileStream) {
            var safeName = _printGuardSafeFileName(activeDoc);
            var uploadUrl =
                PRINTGUARD_BASE_URL +
                "/api/acrobat/upload?filename=" + encodeURIComponent(safeName) +
                "&action=" + encodeURIComponent(actionName) +
                "&profile_id=" + encodeURIComponent(prof) +
                "&current_page=" + encodeURIComponent(String(curPage)) +
                "&open_in_acrobat=1";

            Net.HTTP.request({
                cVerb: "POST",
                cURL: uploadUrl,
                aHeaders: [
                    { name: "Content-Type", value: "application/pdf" },
                    { name: "Accept", value: "application/json" }
                ],
                oRequest: fileStream,
                oHandler: {
                    response: function (msg, uri, err) {
                        _printGuardHandleSyncResponse(msg, err, activeDoc, actionName, prof);
                    }
                }
            });
        } else {
            var payload = {
                path: activeDoc.path,
                current_page: curPage,
                action: actionName,
                profile_id: prof,
                open_in_acrobat: true
            };
            var reqStream = util.streamFromString(JSON.stringify(payload), "utf-8");

            Net.HTTP.request({
                cVerb: "POST",
                cURL: PRINTGUARD_BASE_URL + "/api/acrobat/sync",
                aHeaders: [
                    { name: "Content-Type", value: "application/json" },
                    { name: "Accept", value: "application/json" }
                ],
                oRequest: reqStream,
                oHandler: {
                    response: function (msg, uri, err) {
                        _printGuardHandleSyncResponse(msg, err, activeDoc, actionName, prof);
                    }
                }
            });
        }
    } catch (e) {
        app.alert(
            "Erreur PrintGuard Pro : " + e +
            "\n\nSi 'NotAllowedError' appara\u00eet, autorisez http://127.0.0.1 dans Pr\u00e9f\u00e9rences Acrobat \u2192 S\u00e9curit\u00e9 (renforc\u00e9e).",
            0,
            0,
            "PrintGuard Pro"
        );
    }
    app.endPriv();
});

var fPrintGuard_ShowBoxesMM = app.trustedFunction(function (doc) {
    app.beginPriv();
    try {
        var activeDoc = _printGuardResolveDoc(doc);
        if (!activeDoc) {
            app.endPriv();
            return;
        }
        Net.HTTP.request({
            cVerb: "GET",
            cURL: PRINTGUARD_BASE_URL + "/api/auth/status",
            aHeaders: [{ name: "Accept", value: "application/json" }],
            oHandler: {
                response: function (msg, uri, err) {
                    if (err != undefined) {
                        app.alert(
                            "Le moteur local PrintGuard Pro (127.0.0.1:47821) ne r\u00e9pond pas.\n" +
                            "V\u00e9rifiez l'activation via 'install.command' ou 'start_studio.command'.",
                            0,
                            0,
                            "PrintGuard Pro"
                        );
                        return;
                    }
                    try {
                        var st = JSON.parse(util.stringFromStream(msg, "utf-8"));
                        if (st.locked === true) {
                            if (st.pin_configured === false) {
                                app.alert(
                                    "Aucun code PIN n'est encore d\u00e9fini.\nLancez 'set_pin.command' pour configurer votre PIN.",
                                    1,
                                    0,
                                    "PrintGuard Pro \u2014 PIN requis"
                                );
                                return;
                            }
                            fPrintGuard_PromptPinAndRetry(activeDoc, "show_boxes", "offset_cmyk_300");
                            return;
                        }
                        _printGuardShowBoxesLocal(activeDoc);
                    } catch (e) {
                        app.alert("Impossible de v\u00e9rifier l'activation : " + e, 0, 0, "PrintGuard Pro");
                    }
                }
            }
        });
    } catch (e) {
        app.alert("Impossible de lire les bo\u00eetes PDF : " + e, 0, 0, "PrintGuard Pro");
    }
    app.endPriv();
});

var fPrintGuard_OpenStudio = app.trustedFunction(function () {
    app.beginPriv();
    try {
        app.launchURL(PRINTGUARD_BASE_URL, true);
    } catch (e) {
        app.alert("Ouvrez dans votre navigateur : " + PRINTGUARD_BASE_URL, 3, 0, "PrintGuard Pro");
    }
    app.endPriv();
});

try {
    var _printGuardParentMenu = "Edit";
    try {
        var _topMenus = app.listMenuItems();
        for (var _i = 0; _i < _topMenus.length; _i++) {
            if (_topMenus[_i].cName === "Extensions") {
                _printGuardParentMenu = "Extensions";
                break;
            }
        }
    } catch (_menuCheckErr) {
        _printGuardParentMenu = "Edit";
    }

    try {
        app.addSubMenu({
            cName: "PrintGuardProSubMenu",
            cUser: "PrintGuard Pro",
            cParent: _printGuardParentMenu,
            nPos: 0
        });
    } catch (_subErr) {
        app.addSubMenu({
            cName: "PrintGuardProSubMenu",
            cUser: "PrintGuard Pro",
            cParent: "Edit",
            nPos: 0
        });
    }

    app.addMenuItem({
        cName: "PrintGuardPro_StudioDoc",
        cUser: "1. Analyser ce PDF dans PrintGuard Studio",
        cParent: "PrintGuardProSubMenu",
        cExec: "fPrintGuard_CallEngine(event.target, 'open_studio', 'offset_cmyk_300');",
        cEnable: "event.rc = (event.target != null || (app.activeDocs && app.activeDocs.length > 0));"
    });

    app.addMenuItem({
        cName: "PrintGuardPro_Annotate",
        cUser: "2. Contr\u00f4le Offset & Rapport annot\u00e9 dans Acrobat",
        cParent: "PrintGuardProSubMenu",
        cExec: "fPrintGuard_CallEngine(event.target, 'annotate', 'offset_cmyk_300');",
        cEnable: "event.rc = (event.target != null || (app.activeDocs && app.activeDocs.length > 0));"
    });

    app.addMenuItem({
        cName: "PrintGuardPro_FixFogra51",
        cUser: "3. Pr\u00e9parer Papier Couch\u00e9 \u2014 FOGRA51 (Bleed 3mm + CMJN)",
        cParent: "PrintGuardProSubMenu",
        cExec: "fPrintGuard_CallEngine(event.target, 'fix_fogra51', 'offset_cmyk_300');",
        cEnable: "event.rc = (event.target != null || (app.activeDocs && app.activeDocs.length > 0));"
    });

    app.addMenuItem({
        cName: "PrintGuardPro_FixFogra52",
        cUser: "4. Pr\u00e9parer Papier Offset \u2014 FOGRA52 (Bleed 3mm + CMJN)",
        cParent: "PrintGuardProSubMenu",
        cExec: "fPrintGuard_CallEngine(event.target, 'fix_fogra52', 'offset_cmyk_300');",
        cEnable: "event.rc = (event.target != null || (app.activeDocs && app.activeDocs.length > 0));"
    });

    app.addMenuItem({
        cName: "PrintGuardPro_ShowBoxes",
        cUser: "5. Inspecter Bo\u00eetes de la page active (mm)",
        cParent: "PrintGuardProSubMenu",
        cExec: "fPrintGuard_ShowBoxesMM(event.target);",
        cEnable: "event.rc = (event.target != null || (app.activeDocs && app.activeDocs.length > 0));"
    });

    app.addMenuItem({
        cName: "PrintGuardPro_OpenWeb",
        cUser: "6. Ouvrir PrintGuard Studio (sans PDF)",
        cParent: "PrintGuardProSubMenu",
        cExec: "fPrintGuard_OpenStudio();",
        cEnable: "event.rc = true;"
    });
} catch (initErr) {
    console.println("PrintGuard Pro init error: " + initErr);
}
