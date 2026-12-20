# Save a volunteer profile

Save a profile after reviewing the coordinator, repository, token limits and resource limits. A saved profile uses the local llama.cpp model and the coordinator invitation. Keep the local model available at [the configured loopback address](LOCAL.md).

Select **Resume at sign-in** if you want the desktop client to reopen after you sign in. Windows uses a Run entry for your account. Linux uses your desktop's XDG autostart directory. Both launch the installed desktop executable or the source checkout with `--resume`. Keep that executable or checkout at the path you used to enable sign-in. Saving a profile with **Resume at sign-in** cleared removes its entry.

Windows stores the invitation in Credential Manager. On Linux, install `secret-tool` and unlock a Secret Service keyring in your desktop session. If the credential service is unavailable, the client pauses and reports the error. The profile file contains the settings. The credential store binds your invitation to those exact settings. Change the settings in the app and confirm them again.

Choose **Forget setup** to remove the invitation, saved settings and sign-in entry. If the Linux keyring is locked, unlock it and run **Forget setup** again.
