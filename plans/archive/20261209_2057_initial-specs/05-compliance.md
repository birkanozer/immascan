# 05 — Compliance (KVKK / GDPR)

ImmaScan processes face embeddings of identifiable people (relatives, often third
parties). Under GDPR Art. 9 and KVKK Art. 6, biometric data used to identify a person is a
special category.

## Position

- **Household exemption.** A private individual using ImmaScan for a family archive on
  their own hardware falls under the household exemption (GDPR Art. 2(2)(c); KVKK Art.
  28(1)(a)). The project does not act as a controller or processor: it ships software,
  operates nothing and collects nothing.
- **Other uses.** A user who deploys it for others (studio, association) is a controller
  and is responsible for consent. The README says so, and the PolyForm NC licence
  already forbids commercial use.

## What the software does to help

- **Local only.** No telemetry; faces never leave the install unless the user exports
  them. Exported face names travel inside the image as XMP regions, which is visible in
  the export settings text.
- **Erasure:**
  - Deleting a person removes their samples, crops and embeddings.
  - "Delete all face data" in settings wipes face_samples, face_embeddings and the crops.
- **Data minimisation:** photos are deleted after export per the cleanup policy. Only
  112 px face crops and embeddings persist, needed for recognition.
- **Opt-out of writing faces:** a per-target export option strips face regions and
  person keywords.

## Repo

No real personal photos, faces or names in git: fixtures, docs and screenshots use
synthetic or public-domain images (see 04-security.md, repo hygiene guard).
