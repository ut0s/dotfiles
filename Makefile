.PHONY: init
init:
	bash -x etc/init.sh

.PHONY: install
install:
	bash -x etc/install.sh

.PHONY: deploy
deploy:
	bash -x etc/deploy.sh

.PHONY: lint
lint:
	bash -x etc/lint.sh

.PHONY: sync-status
sync-status:
	bash etc/sync.sh status

.PHONY: sync-diff
sync-diff:
	bash etc/sync.sh diff

.PHONY: sync-pull
sync-pull:
	bash etc/sync.sh pull

.PHONY: sync-push
sync-push:
	bash etc/sync.sh push

.PHONY: brew
brew:
	brew bundle --file=Brewfile
