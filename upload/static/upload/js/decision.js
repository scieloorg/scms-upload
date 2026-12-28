(() => {
    const CORRECTION = 'pending-correction';
    const PRODUCTION = 'ready-to-publish';
    const PUBLICATION = new Set(['ready-to-preview', PRODUCTION]);

    class DecisionController extends window.StimulusModule.Controller {
        static targets = ['action', 'corrections', 'comment', 'publication', 'criticalApprovalReason'];

        connect() {
            this.refresh();
        }

        refresh() {
            const action = this.actionTarget.value;

            this.setVisible(this.correctionsTarget, action === CORRECTION);
            this.setVisible(this.commentTarget, Boolean(action));
            this.setVisible(this.publicationTarget, PUBLICATION.has(action));

            let exceptional = false;
            if (this.hasCriticalApprovalReasonTarget) {
                const reason = this.criticalApprovalReasonTarget.querySelector('select');
                const production = action === PRODUCTION;
                this.setVisible(this.criticalApprovalReasonTarget, production);
                reason.required = production && reason.dataset.exceptionRequired === 'true';
                exceptional = production && (reason.required || Boolean(reason.value));
            }

            this.correctionsTarget.querySelector('select').required = action === CORRECTION;
            this.commentTarget.querySelector('textarea').required = action === CORRECTION || exceptional;
        }

        setVisible(panel, visible) {
            panel.hidden = !visible;
            panel.querySelectorAll('input, select, textarea, button').forEach((field) => {
                field.disabled = !visible;
            });
        }
    }

    window.wagtail.app.register('upload-decision', DecisionController);
})();
