.PHONY: test vendor payload orm release validate-orm test-operator-image

test:
	./provisioning/validate.sh

vendor:
	./provisioning/fetch-vendor.sh

payload:
	./provisioning/build-operator-payload.sh

orm:
	./provisioning/build-orm.sh

# Check provider attributes without using OCI credentials or creating a plan.
validate-orm:
	terraform -chdir=terraform init -backend=false -input=false -lockfile=readonly
	terraform -chdir=terraform validate

# The mock provider is for local tests only; the deployed stack still supports 1.5.7+.
test-operator-image: payload
	terraform -chdir=terraform init -backend=false -input=false -lockfile=readonly
	terraform -chdir=terraform test -test-directory=operator-image-tests

release:
	./provisioning/build-release.sh
