# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.2.0](https://github.com/rishabh21g/prospektor/compare/prospektor-v0.1.0...prospektor-v0.2.0) (2026-12-07)


### Features

* **taxonomy:** map trades and local services for Foursquare and AllThePlaces ([4e4b24e](https://github.com/rishabh21g/prospektor/commit/4e4b24ee1c6d98b3658a489de4ee1be40b134e6a))
* **web:** fit the new search to one screen, with only the questions scrolling ([b3d3b28](https://github.com/rishabh21g/prospektor/commit/b3d3b287f791d7a799fa0fbbfd47a7bf862e76b8))
* **web:** link the Apollo source to an Apollo connection from Data sources ([987e6e0](https://github.com/rishabh21g/prospektor/commit/987e6e02c4a50c01615da5084b6c0b2b1a96ee86))
* **web:** turn the email waterfall on from a new search ([fa8970f](https://github.com/rishabh21g/prospektor/commit/fa8970f232ab4245a534ed64fc96489095b809c8))


### Bug Fixes

* **categories:** resolve industry text with one resolver everywhere ([abe5390](https://github.com/rishabh21g/prospektor/commit/abe53907688a6e06578d97cc42f16eef9f9ef94f))
* **discovery:** filter every source with the expanded canonical set ([d848598](https://github.com/rishabh21g/prospektor/commit/d848598630e5fa9cf164546442b21c6c008ab311))
* **estimate:** count businesses from the region file a search left, and price email finding ([fae61db](https://github.com/rishabh21g/prospektor/commit/fae61db1998b1e220fa930547ac5a2bdd28ddf77))
* **google-places:** run at most three passes for a broad word ([3f27ebb](https://github.com/rishabh21g/prospektor/commit/3f27ebbe3f5390ae355de20d144b93a32df01978))
* **leads:** store each lead's category path and filter leads by it ([4c82038](https://github.com/rishabh21g/prospektor/commit/4c82038951711374a309b0da737a5d7eb275deb5))
* parse HTML with selectolax's lexbor backend ([#4](https://github.com/rishabh21g/prospektor/issues/4)) ([4073b98](https://github.com/rishabh21g/prospektor/commit/4073b985ee738b9d3a6ca8223d50e61b6828d3e5))
* **web:** centre the leads checkboxes, keep rows under the sticky header, and add icons ([0105710](https://github.com/rishabh21g/prospektor/commit/01057106ec752c3bcd4a66714fe38613434645d7))
* **web:** stop React warning about the theme script on client renders ([7a03fbe](https://github.com/rishabh21g/prospektor/commit/7a03fbea6df34761494045d908844f2776340027))


### Performance Improvements

* crawl 16 sites at once on a 2 vCPU host and size the rest to match ([9ab631e](https://github.com/rishabh21g/prospektor/commit/9ab631e35fd8bc584a73905ba03c7b840edd002b))


### Documentation

* show the app in the README with screenshots and live links ([#5](https://github.com/rishabh21g/prospektor/issues/5)) ([46a5150](https://github.com/rishabh21g/prospektor/commit/46a5150f61e8de97a9bf09622d11746557df7119))

## [Unreleased]
