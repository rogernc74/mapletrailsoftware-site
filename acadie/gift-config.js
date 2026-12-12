import {billingConfig} from './billing-config.js';

const preview = billingConfig.preview === true;
const [projectId, apiBase] = preview
  ? ['acadie-staging', 'https://us-central1-acadie-staging.cloudfunctions.net']
  : ['acadie-19d53', 'https://us-central1-acadie-19d53.cloudfunctions.net'];

export const giftConfig = Object.freeze(billingConfig.enabled && billingConfig.giftEnabled
  && billingConfig.firebase?.projectId === projectId && billingConfig.apiBase === apiBase
  && billingConfig.appCheckSiteKey ? {
  enabled: true,
  ...(preview && {preview: true}),
  firebase: billingConfig.firebase,
  appCheckSiteKey: billingConfig.appCheckSiteKey,
  apiURL: `${apiBase}/acadieGiftWebsite`,
} : {enabled: false});
