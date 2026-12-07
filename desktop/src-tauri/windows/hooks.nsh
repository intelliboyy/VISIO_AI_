; Installer hooks (tauri.conf.json bundle.windows.nsis.installerHooks).
; A site's WhatsApp credentials are delivered as "visio-whatsapp.env" next to the setup .exe, never inside it: when the
; file is there, the installer copies it into the app's data folder, where the service reads it at start.
; The file format is backend/app/whatsapp/.env.example.

!macro NSIS_HOOK_POSTINSTALL
  IfFileExists "$EXEDIR\visio-whatsapp.env" 0 visio_whatsapp_done
    CreateDirectory "$LOCALAPPDATA\VisioIT Solutions"
    CreateDirectory "$LOCALAPPDATA\VisioIT Solutions\Visio-IT VMS"
    CopyFiles /SILENT "$EXEDIR\visio-whatsapp.env" "$LOCALAPPDATA\VisioIT Solutions\Visio-IT VMS\whatsapp.env"
    DetailPrint "WhatsApp settings installed."
  visio_whatsapp_done:
!macroend
