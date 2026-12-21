# Save a volunteer profile

Save a profile after reviewing the coordinator, repository, token limits and resource limits. A saved profile uses the local llama.cpp model and the coordinator invitation. Keep the local model available at [the configured loopback address](LOCAL.md).

Select **Resume at sign-in** if you want the desktop client to reopen after you sign in. Windows uses a Run entry for your account. Linux uses your desktop's XDG autostart directory. macOS uses a user LaunchAgent in `~/Library/LaunchAgents`. The entry launches the desktop executable or the source checkout with `--resume`. Keep the app or checkout at the path you used to enable sign-in. Clear **Resume at sign-in** and save to remove the entry for future sign-ins.

Windows stores the invitation in Credential Manager. On Linux, install `secret-tool` and unlock a Secret Service keyring in your desktop session. On macOS, unlock your Keychain and allow the desktop app to access its invitation if macOS asks. If the credential service is unavailable, the client pauses and reports the error. The profile file contains the settings. The credential store binds your invitation to those exact settings. Change the settings in the app and confirm them again.

Choose **Forget setup** to remove the invitation, saved settings and sign-in entry. If your keyring or Keychain is locked, unlock it and run **Forget setup** again.
